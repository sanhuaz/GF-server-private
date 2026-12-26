"""handlers.py 梯队/重装训练域原文搬运（源：server/handlers.py「A6 自律作战」14782-14956、「A3 技能训练（实抓定案）」14957-15132、「A3 梯队训练/强化」15133-15483、「电子脉冲」16801-17223、「重装部队技能训练（F 组）」17224-17585、「A3b 重装部队（Squad/）扩展端点」17586-18226、「A4 装备开发」18227-19382；_squad_row/_squad_tables/_stc_objs 三处定义与 _game_config_str 前份(17263-17271)已上提 .common 未搬，段内混入的「妖精制造（Fairy 族）」15484-16527、「妖精族 5 条缺路由」16528-16800 两分节未搬、留在原处）。"""
import json
import os
import random

import fixcost
import state
from .common import _rb_tick

from .common import _advance_gun_exp, _gun_max_hp
from .common import l1, stc, handler, _cache, _lock, _stc_objs, _stc_rows, _arg_int, _gun_row_by_id, _req_int, _fi_int, _ensure_plain_ack, _quest_tick, _game_config_int, STC_DIR, _gun_collect_add, _impulse_due, _new_gun_row, settle_impulse
from .common import (_game_config_str, _item_num, _mi_int, _stc_zip_rows)
from .factory import _upgrade_act_type  # 缺 type 旧训练行的统一类型推断
from .factory import _GiftReject, _gift_favor_gain, _book_target


# ================================================================ A6 自律作战
# 线格式（反汇编 Request*::Request）：
#   StartAutoMission {team_ids, auto_mission_id, number, is_quick}
#   QuickAutoMission {auto_mission_id} / AbortAutoMission {auto_mission_id}
# 端点名沿用实抓的 Automission/finishAutomission 命名（start/quick/abort 未实抓，
# 注册多别名兜底；实机走查时按 logcat 真名校正）。


@handler("Automission/startAutoMission")
@handler("Automission/startAutomission")
def start_auto_mission(uid, req):
    """开始自律：写 auto_mission_act_info 行（客户端据此显示自律中）。

    行形状与官方样本**逐键同形**（samples.json 的 auto_mission_act_info）：
      {"id","user_id","auto_mission_id","team_ids","end_time","number"}
    没有 start_time（旧实现写 start_time 是错的：客户端倒计时读 end_time，
    缺它时倒计时为 0/不显示，CBT-08）。
    end_time = now + 5039.duration × number；is_quick=1 时 end_time=now
    并按 quick_auto_mission_num 扣 item 525（本档 60:1;120:2;9999:3）。
    """
    mid = int(req.get("auto_mission_id") or 0)
    teams = _parse_team_ids(req.get("team_ids"))
    try:
        number = max(1, int(req.get("number") or 1))
    except (TypeError, ValueError):
        number = 1
    number = min(number, _auto_mission_max_number())
    is_quick = bool(req.get("is_quick"))
    row = _auto_mission_row(mid)
    if row is None:
        d = state.load()
        resp = {"auto_mission_act_info": d.get("auto_mission_act_info", []),
                "user_info": state.ui(d)}
        # 8 个结算键在开始响应里也给一份零值壳：客户端结算面板解析器对
        # 缺键会 get_Count 抛 "JsonData instance has to be initialized"。
        resp.update({"success_number": 0, "add_user_exp": 0, "add_gun": [],
                     "free_exp": 0, "add_equip": [], "add_prize": [],
                     "add_gun_exp": [], "add_fairy_exp": []})
        return resp
    duration = max(1, _mi_int(row, "duration", 1))
    # 全体出征闸门：5039.team_count 是要求的最少队伍数；不够只记录不拦截
    # （客户端 isResourceEnough 的口径尚未实机对照，避免误拒正常请求）。
    need_teams = _mi_int(row, "team_count")
    if need_teams and len(teams) < need_teams:
        print("[automission] start mid=%s teams=%s < team_count=%s"
              % (mid, teams, need_teams), flush=True)
    now = state.now()
    end_time = now if is_quick else now + duration * number

    def apply(d):
        acts = d.setdefault("auto_mission_act_info", [])
        if not isinstance(acts, list):
            acts = d["auto_mission_act_info"] = []
        acts[:] = [a for a in acts
                   if str(a.get("auto_mission_id")) != str(mid)]
        acts.append({"id": state.next_id(d, "auto_mission_act_info"),
                     "user_id": str(state.ui(d).get("id") or ""),
                     "auto_mission_id": str(mid),
                     "team_ids": ",".join(teams),
                     "end_time": str(end_time),
                     "number": str(number)})
        if is_quick:
            item = _game_config_int("quick_auto_mission_item", 525)
            cost = min(_quick_auto_cost(duration), _item_number(d, item))
            if cost > 0:
                state.add_item(d, item, -cost)
        return True

    state.mutate(apply, "Automission/startAutoMission id=%s teams=%s n=%s quick=%s"
                 % (mid, teams, number, is_quick))
    d = state.load()
    return {
        "auto_mission_act_info": d.get("auto_mission_act_info", []),
        "user_info": state.ui(d),
        # 8 个结算键的零值壳（理由同上方 row is None 分支）。
        "success_number": 0, "add_user_exp": 0, "add_gun": [],
        "free_exp": 0, "add_equip": [], "add_prize": [],
        "add_gun_exp": [], "add_fairy_exp": [],
    }


@handler("Automission/abortAutoMission")
@handler("Automission/abortAutomission")
def abort_auto_mission(uid, req):
    """中止自律：移除 act 行（不结算）。"""
    mid = int(req.get("auto_mission_id") or 0)

    def apply(d):
        acts = d.get("auto_mission_act_info") or []
        d["auto_mission_act_info"] = [a for a in acts
                                      if int(a.get("auto_mission_id") or 0) != mid]
        return True

    state.mutate(apply, "Automission/abortAutoMission id=%s" % mid)
    d = state.load()
    return {"auto_mission_act_info": d.get("auto_mission_act_info", []),
            "user_info": state.ui(d)}


@handler("Automission/quickAutoMission")
@handler("Automission/quickAutomission")
def quick_auto_mission(uid, req):
    """快速自律（立即完成）：清 act 行，按 5039 立即结算。

    与 finishAutomission 共用 _automission_settle；number 取 act 行/请求，
    按 quick_auto_mission_num 扣 item 525 后一次性发满批收益（CBT-09/10）。
    """
    mid = int(req.get("auto_mission_id") or 0)

    def apply(d):
        acts = d.get("auto_mission_act_info") or []
        act = None
        for r in acts:
            if str(r.get("auto_mission_id")) == str(mid):
                act = r
                break
        d["auto_mission_act_info"] = [
            a for a in acts if str(a.get("auto_mission_id")) != str(mid)]
        try:
            number = max(1, int((act or {}).get("number")
                                or req.get("number") or 1))
        except (TypeError, ValueError):
            number = 1
        number = min(number, _auto_mission_max_number())
        teams = _parse_team_ids((act or {}).get("team_ids")
                                if act is not None else req.get("team_ids"))
        item = _game_config_int("quick_auto_mission_item", 525)
        cost = min(_quick_auto_cost(_auto_mission_duration(mid)),
                   _item_number(d, item))
        if cost > 0:
            state.add_item(d, item, -cost)
        return _automission_settle(d, mid, number, teams)

    res = state.mutate(apply, "Automission/quickAutoMission id=%s" % mid)
    d = state.load()
    res["auto_mission_act_info"] = d.get("auto_mission_act_info", [])
    res["user_info"] = state.ui(d)
    return res


@handler("Mission/autoMissionPresets")
def mission_auto_mission_presets(uid, req):
    """保存/读取自律作战预设（URL 表 tools/_round2/_urls_full.txt:510）。

    请求实抓形状（mission_bodies.log:4981）：{"automission_presets": "<json串>"}。
    L1 落 automission_presets_info = {user_id, automission_presets}（与登录
    下发的 Index/index 同形）；请求给对象/数组时先 dumps 成串再存。
    响应同时回 info 块和同串，客户端读哪层都能拿到。
    """
    raw = req.get("automission_presets")
    if raw is None:
        raw = req.get("presets")
    if raw is None:
        # 没有携带预设串 = 读请求：原样回 L1 里已有的块，不要清空。
        d = state.load()
        info = d.get("automission_presets_info") or {}
        return {"automission_presets_info": info,
                "automission_presets": info.get("automission_presets", ""),
                "user_info": state.ui(d)}
    if isinstance(raw, (dict, list)):
        raw = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    val = str(raw or "")

    def apply(d):
        info = {"user_id": str(state.ui(d).get("id") or ""),
                "automission_presets": val}
        d["automission_presets_info"] = info
        return info

    info = state.mutate(apply, "Mission/autoMissionPresets len=%d" % len(val))
    return {"automission_presets_info": info,
            "automission_presets": val,
            "user_info": state.ui(state.load())}


# ================================================================ A3 技能训练（实抓定案）
# 实抓（2026-10-02，研发-技能训练）：
#   请求 Gun/skillUpgrade {skill, if_quick, gun_with_user_id, upgrade_slot, to_level}
#
# 【2026-10-14 实机验收修正：本端点响应必须是**明文 ack `[]`**】
#   验收实证：点「开始训练」→ 客户端弹「程序运行错误！请重新登录！」+ 响应原文，
#   logcat：`Gun/skillUpgrade / ConnectionController:ProcessExceptionReport /
#   CheckONE(String) / ResearchSkillTrainingController:RequestBeginTrainingHandle(WWW)`；
#   响应体落盘 logs/mission_bodies.log 是带 '#' 的标准信封（gzip）。
#   反汇编：ConnectionController::CheckONE（VA 0x27ab950）内 `bl AuthCode::Decode`
#   （0x27aba28，不剥 '#'、不解压）后与常量比较，常量经 lit_slot 解出（slot
#   0x7a01c28）= **"[]"** —— 不等就 ProcessExceptionReport。
#   ⇒ 本端点与 Gun/teamGun、Gun/fixFinish 同口径：登记进 gfserver.PLAIN_ACK_ROUTES
#     且 handler 回 `[]`（客户端不解析响应体，本地按请求参数更新）。
#   注：客户端字面量表里只有 'Gun/skillUpgrade' 一个（idx 5890），
#   Gun/skillUpgradeFinish / Gun/finishSkillUpgrade 是本地移植自造的别名（客户端从不调），
#   一并按明文 ack 处理以保持一致。
# 本地移植口径（2026-10-15 重做，见下面 gun_skill_upgrade 的 docstring）：有计时的训练
# 写 L1 `upgrade_act_info`（type=1，end_time = now + Σ该档各级 5001.skill_up_time，
# **不是 now**），到点由 Gun/finishUpgrade / Gun/quickUpgrade / 登录结算落账；
# if_quick=1（或该档全为 0 秒）时立即把 skillN 置到 to_level，并按**计时级数**扣
# 快速训练契约（item 8）。旧的「写 squad_skill_slot、endTime=now、快速完成不扣
# 道具」口径已废弃——本批 deviation③④⑤ 重做前的老注释，勿再按它实现。


@handler("Gun/skillUpgrade")
def gun_skill_upgrade(uid, req):
    """人形技能训练开始（开发）。**响应必须是明文 ack `[]`**（已登记
    PLAIN_ACK_ROUTES）。

    2026-10-15 重做（5001 表 + 官方 upgrade_act_info schema）：1-5 级
    skill_up_time=0（秒完成）；6-10 级每级 36000s。每级消耗训练资料
    （train_coin_type 1/2/3 = user_info.coin1/2/3）。有计时的训练写 L1
    upgrade_act_info（type=1），到点由 Gun/finishUpgrade、Gun/quickUpgrade
    或登录结算落账；if_quick=1 时立即完成并扣快速训练契约（item 8，按计时级数）。

    **已知口径差（契约「批次1-4」deviation②，有意不改）**：实机 6→7 客户端面板
    显示「训练时间 08:54:00」= 36000×0.89（旁注「*用时缩减 11%」），而这里写的
    end_time 是 now + **原表值** 36000（10:00:00）。那 11% 的来源未定位，契约的
    blocker(a) 也把它列为未证实（候选：研发栏位/家具/誓言加成），故按契约「先定
    来源再决定是否折算」保持原表值。同族先例见 handlers.py:8381-8386（情报中心
    周期对「功能技能缩减」用实测常量兜底 + TODO）——**要折算必须先拿到来源**，
    不要直接硬编码 0.89。"""
    gun_key = str(req.get("gun_with_user_id") or "")
    try:
        slot = int(req.get("upgrade_slot") or 1)
        skill = int(req.get("skill") or 1)
        to_level = int(req.get("to_level") or 1)
        if_quick = int(req.get("if_quick") or 0)
    except (TypeError, ValueError):
        return []

    def apply(d):
        row = _gun_row_by_id(d, gun_key)
        if row is None:
            return "no-gun"
        try:
            cur = int(row.get("skill%d" % skill) or 0)
        except (TypeError, ValueError):
            cur = 0
        if to_level <= cur:
            return "noop"
        plan = _skill_train_plan(row.get("gun_id"), skill, cur, to_level)
        if plan is None:
            state.log_note("Gun/skillUpgrade 查表失败 gun=%s skill=%d %d->%d"
                           % (gun_key, skill, cur, to_level))
            return "no-cfg"
        dur, timed, coins = plan
        # 扣训练资料（coin1/2/3，允许透支：客户端已本地扣减并乐观更新）
        ui = state.ui(d)
        for ctype, cnum in coins.items():
            key = "coin%d" % ctype
            ui[key] = str(int(ui.get(key) or 0) - cnum)
        acts = _upgrade_acts(d)
        for a in list(acts):                      # 同槽旧记录先清（重开覆盖）
            if str(a.get("upgrade_slot")) == str(slot):
                acts.remove(a)
        if dur <= 0 or if_quick:
            field = "skill%d" % skill
            row[field] = str(max(cur, to_level))
            if if_quick and timed > 0:
                _pay_quick_train(d, timed)
            # 立即完成（1-5 级 0 秒 / if_quick）不走 _apply_gun_skill_act，
            # 任务进度要在这里补记一次（口径同该函数：upgrade +
            # upgrade_skill，bingo「技能升级」人形/妖精皆可）。
            _quest_tick(d, "upgrade", "upgrade_skill")
            return "done quick=%d timed=%d coins=%s" % (if_quick, timed, coins)
        acts.append({
            "user_id": state.ui(d).get("id"),
            "gun_with_user_id": gun_key,
            "skill": str(skill), "upgrade_slot": str(slot),
            "fairy_with_user_id": "0", "sangvis_with_user_id": "0",
            "end_time": str(state.now() + dur), "type": "1",
            # 本地移植扩展键（客户端只读它认识的键）
            "to_level": str(to_level), "timed": str(timed), "dur": str(dur)})
        return "start dur=%d timed=%d coins=%s" % (dur, timed, coins)

    state.mutate(apply, "Gun/skillUpgrade gun=%s slot=%s skill=%d lv=%d quick=%d"
                 % (gun_key, slot, skill, to_level, if_quick))
    return []


@handler("Gun/finishUpgrade")
@handler("Gun/skillUpgradeFinish")
@handler("Gun/finishSkillUpgrade")
def gun_finish_upgrade(uid, req):
    """技能训练正常完成（计时到点后客户端来领）。明文 ack `[]`
    （SkillNormalFinishHandle meta 63126 → CheckONE）。未到点回 [] 不动账。

    `Gun/skillUpgradeFinish` / `Gun/finishSkillUpgrade` 是**本地移植自造别名**
    （客户端字面量表里只有 'Gun/skillUpgrade' 一个，从不调这两个），原先它们
    只去清 `squad_skill_slot`（旧设计残留，与 upgrade_act_info 无关）；按契约
    deviation⑤「改指 upgrade_act_info」改为与 Gun/finishUpgrade 同一实现。
    三者都已在 gfserver.py 的 PLAIN_ACK_ROUTES 里，回 [] 不变。
    """
    try:
        slot = str(int(req.get("upgrade_slot") or req.get("slot") or 1))
    except (TypeError, ValueError):
        slot = "1"

    def apply(d):
        acts = _upgrade_acts(d)
        for a in list(acts):
            if str(a.get("upgrade_slot")) != slot or \
                    _upgrade_act_type(a) != "1":
                continue
            try:
                due = int(a.get("end_time") or 0)
            except (TypeError, ValueError):
                due = 0
            if due > state.now():
                return "not-due"
            _apply_gun_skill_act(d, a)
            acts.remove(a)
            return "done"
        return "no-act"

    state.mutate(apply, "Gun/finishUpgrade slot=%s" % slot)
    return []


@handler("Gun/quickUpgrade")
def gun_quick_upgrade(uid, req):
    """技能训练快速完成（快速训练契约）。明文 ack `[]`（SkillQuicklyFinishHandle
    meta 63131 → CheckONE；发送器 ResearchAction::RequestSkillTrainingQuickFinish
    meta 63128，请求 {upgrade_slot}）。扣契约数 = 该训练的计时级数
    （1-5 级不计时，不扣；实抓 10:46:27 点「快速完成」时本端点未注册 → 弹窗）。"""
    try:
        slot = str(int(req.get("upgrade_slot") or 1))
    except (TypeError, ValueError):
        slot = "1"

    def apply(d):
        acts = _upgrade_acts(d)
        for a in list(acts):
            if str(a.get("upgrade_slot")) != slot or \
                    _upgrade_act_type(a) != "1":
                continue
            try:
                timed = int(a.get("timed") or 0)
            except (TypeError, ValueError):
                timed = 0
            if timed > 0:
                _pay_quick_train(d, timed)
            _apply_gun_skill_act(d, a)
            acts.remove(a)
            return "done timed=%d" % timed
        return "no-act"

    state.mutate(apply, "Gun/quickUpgrade slot=%s" % slot)
    return []


# 注：Gun/skillUpgradeFinish / Gun/finishSkillUpgrade 两个本地移植自造别名已并入
# gun_finish_upgrade（见上），原先只清 squad_skill_slot 的死实现已删除
# ——契约 deviation⑤。


# ================================================================ A3 梯队训练/强化
# 请求线格式来自反汇编（Request*::Request 里 WritePropertyName 的字面量）：
#   SquadTraining      {squad_with_user_id, num}
#   SquadTrainFinish   {train_slot, if_quick}
#   SquadStrengthen    {squad_with_user_id, strengthen_info:{<SquadAttriType>:n}}
#   SquadUpSkill       {squad_with_user_id, skill_slot, skill, if_quick, to_level}
#   SquadFinishSkill   {skill_slot}
#   SquadChipStrengthen{user_id, chip_with_user_id, foods:[...]}
# 响应键同样是反汇编（SuccessJsonHandleData 的 get_Item 字面量）。
# 端点 URL 路径名尚未实抓（客户端 URL 常量在加密的 RequestUrls::.cctor），
# 先按 URL 字段名注册 + 多别名兜底，实机走查时按 404 日志校正。

ITEM_TRAIN_REPORT = 46        # 5000 sp_battle_report


@handler("Gun/teamGun")
def gun_team_gun(uid, req):
    """梯队编成提交（编入/移出/换位一次提交整表）。实抓（2026-10-05 13:20）：

      {"team_id":1,"team_set":{"1":419284751,"2":185727002,"3":450429007,
                               "4":0,"5":0}}

    team_set = 完整槽位表（槽位 1..5 → 枪实例 id，0=空槽）。
    **响应必须是空 JSON 数组 `[]`**：`RequestChangeGunLocation::SuccessHandleData`
    (0x27e7a9c) 先调 `ConnectionController::CheckONE`(0x27ab950) 校验，其语义
    （反汇编 + 运行时字符串实证，2026-10-05）：
      `text == "1"` 或 `AuthCode::Decode(text, ConnectionController.statics+0x28) == "[]"`
    才为真；否则直接弹「程序运行错误！请重新登录！ <响应原文>」（错误码 0x186ee，
    消息表 _78）并跳过本地应用。回 `{}` 或 unhandled 信封都会触发该弹窗
    （2026-10-05 两次实测）——真实服务端此端点回的就是 `[]`。
    L1 落账口径（gun_with_user_info 实证，满编队 3/12 的字段分布）：
      team_id = 队伍号；location = 槽位号（1..5）；position = 阵型格（7..14，保留不动）。
    移出队伍 → team_id/location 归 0（position 保留，与既有无队枪口径一致）。"""
    team_id = int(req.get("team_id") or 0)
    team_set = req.get("team_set") or {}
    if not team_id or not isinstance(team_set, dict):
        return []
    want = {}
    for slot, gid in team_set.items():
        try:
            gid = int(gid)
            slot = int(slot)
        except (TypeError, ValueError):
            continue
        if gid and 1 <= slot <= 5:
            want[str(gid)] = slot

    def apply(l1):
        moved_in = moved_out = 0
        for g in l1.get("gun_with_user_info") or []:
            gid = str(g.get("id"))
            if gid in want:
                g["team_id"] = str(team_id)
                g["location"] = str(want[gid])
                moved_in += 1
            elif str(g.get("team_id") or 0) == str(team_id):
                g["team_id"] = "0"
                g["location"] = "0"
                moved_out += 1
        return moved_in, moved_out

    mi, mo = state.mutate(apply, "teamGun: team %s in=%s out=%s"
                          % (team_id, len(want), "?"))
    print("[formation] teamGun team=%s in=%s out=%s" % (team_id, mi, mo),
          flush=True)
    return []


@handler("Gun/teamGuns")
def gun_team_guns(uid, req):
    """梯队内人形槽位拖拽换位（多只一次提交）。实机实抓（2026-10-24）：

      {"team_id":1,"guns":{"185299075":1,"360909569":2}}

    guns = {枪实例 id: 目标槽位 1..5}，只含本次变动的人形（两只互换时
    两只都在表里）。**响应必须是明文 AuthCode 载荷 `[]`**：与 Gun/teamGun
    同族（编成界面 FormationController 的 CheckONE 路径，见上方注释与
    gfserver.PLAIN_ACK_ROUTES）；未注册时回 '#'+gzip 兜底 → 客户端弹
    「程序运行错误！请重新登录！ <响应原文>」且换位不生效（2026-10-24 实机
    regression_84_after_drag.png 实证）。
    L1 落账：team_id = 队伍号；location = 目标槽位（position 阵型格不动，
    与 Gun/teamGun 同口径）。目标槽位被同队未提交人形占用时按交换处理：
    占位者回退到提交者原槽位；提交者原不在本队则占位者离队（team_id/
    location 归 0）。
    """
    team_id = _req_int(req, "team_id", 0)
    guns = req.get("guns")
    if not team_id or not isinstance(guns, dict):
        return []
    want = {}
    for gid, slot in guns.items():
        try:
            gid = int(gid)
            slot = int(slot)
        except (TypeError, ValueError):
            continue
        if gid > 0 and 1 <= slot <= 5:
            want[str(gid)] = slot
    if not want:
        return []

    def apply(l1):
        rows = l1.get("gun_with_user_info") or []
        by_id = {str(g.get("id")): g for g in rows}
        old = {}
        for gid in want:
            g = by_id.get(gid)
            if g is None:
                continue
            try:
                old_loc = int(g.get("location") or 0)
            except (TypeError, ValueError):
                old_loc = 0
            old[gid] = (str(g.get("team_id") or "0"), old_loc)
        moved = 0
        for gid, slot in want.items():
            g = by_id.get(gid)
            if g is None:
                continue
            g["team_id"] = str(team_id)
            g["location"] = str(slot)
            moved += 1
        swapped = 0
        target_slots = set(want.values())
        for g in rows:
            gid = str(g.get("id"))
            if gid in want:
                continue
            if str(g.get("team_id") or "0") != str(team_id):
                continue
            try:
                loc = int(g.get("location") or 0)
            except (TypeError, ValueError):
                loc = 0
            if loc not in target_slots:
                continue
            owner = next((mid for mid, slot in want.items()
                          if slot == loc and mid in by_id), None)
            if owner is None:
                continue
            old_team, old_loc = old.get(owner, ("0", 0))
            if old_team == str(team_id) and old_loc and \
                    old_loc not in target_slots:
                g["location"] = str(old_loc)
            else:
                g["team_id"] = "0"
                g["location"] = "0"
            swapped += 1
        return moved, swapped

    moved, swapped = state.mutate(
        apply, "teamGuns: team %s slots=%r" % (team_id, want))
    print("[formation] teamGuns team=%s moved=%s swapped=%s"
          % (team_id, moved, swapped), flush=True)
    return []


@handler("Gun/setPosition")
def gun_set_position(uid, req):
    """编成确认后保存人形阵型格坐标（实抓 2026-10-25 13:16）：

      {"450429007":7,"185299075":8,"225938738":9,"360909569":12,"419290320":13}

    键 = 枪实例 id（gun_with_user_info.id），值 = 阵型格 position（7..14，
    不是槽位 1..5）。与 `Gun/presetToTeam` 行内 `position` 同口径：
    `handlers.py` 的 presetToTeam 写的是 `g["position"] = str(pos)`。

    为什么必须有：未注册时客户端收到 `'#'+gzip` 兜底（117B），编成确认后
    弹「程序运行错误！请重新登录！」并强制重登（`requests.log:173455`；
    crashlog 12998-13018）。响应必须是明文 ack `[]`（FormationController
    的 CheckONE 路径，与 Gun/teamGuns 同族）。

    L1 只改 `position`，不动 team_id/location；未知/坏 id 忽略。
    """
    want = {}
    for gid, pos in (req or {}).items():
        try:
            gid = int(gid)
            pos = int(pos)
        except (TypeError, ValueError):
            continue
        if gid > 0 and pos >= 0:
            want[str(gid)] = pos
    if not want:
        return []

    def apply(l1):
        n = 0
        for g in l1.get("gun_with_user_info") or []:
            gid = str(g.get("id"))
            if gid in want:
                g["position"] = str(want[gid])
                n += 1
        return n

    n = state.mutate(apply, "Gun/setPosition n=%d" % len(want))
    print("[formation] setPosition updated=%s/%s" % (n, len(want)), flush=True)
    return []


@handler("Gun/exchangeTeam")
def gun_exchange_team(uid, req):
    """梯队顺序交换（编成界面左侧梯队列表拖拽）。实抓（2026-10-05 14:51）：

      {"team_a":13,"team_b":1}

    语义 = **两个梯队整体互换编号**（不是互换内容物）。客户端
    `RequestExchangeTeam::SuccessHandleData`(0x2b16354) 反汇编实证的本地动作：
      · 遍历 A 队人形 `GF.Battle.Gun::set_teamId(B)`；遍历 B 队人形 set_teamId(A)；
      · 两个 team 对象自身的 id 字段互换（+0x1c）；
      · 末尾 `GameData::UpdateTeamList()` 重建列表。
    所以服务端 L1 要把这两个编号下的**全部从属数据**对调：
      gun_with_user_info.team_id（人形本体随编号走，槽位 location / 阵型格
      position 不参与交换）、fairy_with_user_info.team_id（妖精）、
      sangvis_team_with_user_info.team_id（融合势力梯队，实测 2 号/14 号是）。
    响应约定与 Gun/teamGun 相同：**明文 AuthCode 载荷 `[]`**（先过
    `ConnectionController::CheckONE`，见 gfserver.py PLAIN_ACK_ROUTES）。
    """
    try:
        a = int(req.get("team_a") or 0)
        b = int(req.get("team_b") or 0)
    except (TypeError, ValueError):
        return []
    if not a or not b or a == b:
        return []

    def apply(l1):
        na = nb = 0
        for g in l1.get("gun_with_user_info") or []:
            tid = str(g.get("team_id") or 0)
            if tid == str(a):
                g["team_id"] = str(b)
                na += 1
            elif tid == str(b):
                g["team_id"] = str(a)
                nb += 1
        fa = fb = 0
        for f in (l1.get("fairy_with_user_info") or {}).values():
            tid = str(f.get("team_id") or 0)
            if tid == str(a):
                f["team_id"] = str(b)
                fa += 1
            elif tid == str(b):
                f["team_id"] = str(a)
                fb += 1
        sa = sb = 0
        for t in l1.get("sangvis_team_with_user_info") or []:
            tid = str(t.get("team_id") or 0)
            if tid == str(a):
                t["team_id"] = str(b)
                sa += 1
            elif tid == str(b):
                t["team_id"] = str(a)
                sb += 1
        return na, nb, fa, fb, sa, sb

    na, nb, fa, fb, sa, sb = state.mutate(
        apply, "exchangeTeam: %s<->%s" % (a, b))
    print("[formation] exchangeTeam %s<->%s guns=%s/%s fairy=%s/%s sangvis=%s/%s"
          % (a, b, na, nb, fa, fb, sa, sb), flush=True)
    return []


@handler("Fairy/teamFairy")
def fairy_team_fairy(uid, req):
    """梯队装配/卸下妖精。实抓（2026-10-05 15:18 / 15:25）：

      {"team_id":1,"fairy_with_user_id":2212331}     ← 妖精面板选一只
      {"team_id":0,"fairy_with_user_id":2212331}     ← 面板左侧「移除梯队」

    `fairy_with_user_id` = `fairy_with_user_info` 的键（妖精实例 id）。
    **team_id=0 表示卸下**（把该妖精的 team_id 归 0），不是无效请求——
    客户端本地会立刻摘掉妖精（作战效能回落到装配前），服务端必须同步，
    否则重登后妖精又回来了（2026-10-05 实测踩到）。
    一个梯队最多挂一只妖精（客户端妖精格只有一个，L1 实测每队 ≤1 只），
    所以装配时先把目标队原有妖精摘掉（team_id 归 0）再挂新的；
    妖精换队不影响 `equip_id`/技能/等级等同行字段。
    响应约定同 Gun/teamGun：**明文 AuthCode 载荷 `[]`**（先过
    `ConnectionController::CheckONE`）——回普通 `#` 信封会弹
    「程序运行错误！请重新登录！ <响应原文>」（2026-10-05 实测，见
    gfserver.py PLAIN_ACK_ROUTES）。
    """
    try:
        team_id = int(req.get("team_id") or 0)
    except (TypeError, ValueError):
        return []
    fid = str(req.get("fairy_with_user_id") or 0)

    def apply(l1):
        fairies = l1.get("fairy_with_user_info") or {}
        if not isinstance(fairies, dict):
            return 0, 0, 0
        if not team_id:                        # 卸下指定妖精
            row = fairies.get(fid)
            if not isinstance(row, dict):
                return 0, 0, 0
            had = str(row.get("team_id") or 0) != "0"
            row["team_id"] = "0"
            return 0, 0, 1 if had else 0
        cleared = 0
        for f in fairies.values():
            if str(f.get("team_id") or 0) == str(team_id):
                f["team_id"] = "0"
                cleared += 1
        row = fairies.get(fid)
        if not isinstance(row, dict):
            return 0, cleared, 0
        row["team_id"] = str(team_id)
        return 1, cleared, 1

    added, cleared, found = state.mutate(
        apply, "teamFairy: team=%s fairy=%s" % (team_id, fid))
    print("[formation] teamFairy team=%s fairy=%s added=%s cleared=%s found=%s"
          % (team_id, fid, added, cleared, found), flush=True)
    return []


# ---------------------------------------------------------------- 电子脉冲
# 电子脉冲 = 道具 604，由协议控制中心「脉冲反应堆」（furniture_establish 901xx）
# 生产：本档 90110（等级10）parameter_1='43200:1'（12 小时 1 枚）、parameter_2='14'
# （上限）。客户端显示「3/14 00:00:00」= 道具 604 的 number/上限 + 距下一枚的倒计时
# （倒计时由客户端本地算：last_recover_time + 周期 - now；进协议控制中心时
# Sangvis/gashaRecover 连打 3 次拉数据）。本地移植没有常驻定时器 → 登录与捕获屏请求时
# 按时间戳补算（与 settle_fixes / Dorm/get_data_cell 同套路）。
IMPULSE_ITEM = "604"
IMPULSE_PERIOD = 43200    # 秒/枚（反应堆等级 10 口径，兜底用）
IMPULSE_MAX = 14          # 上限（反应堆等级 10 口径，兜底用）


def settle_impulse_now():
    """登录时的脉冲结算（没到产出点就不写盘）。"""
    if not _impulse_due(state.load()):
        return 0
    return state.mutate(settle_impulse, "settleImpulse: 电子脉冲按时间恢复")


@handler("Gun/fixGuns")
def gun_fix_guns(uid, req):
    """人形修复开始。实抓（2026-10-05 15:43）：

      {"if_quick":1,"fix_guns":{"184798526":1}}   ← 勾了「开启快速修复」
      {"if_quick":0,"fix_guns":{"419284751":1}}   ← 普通修复（旧会话实抓）

    `if_quick`=1 = 修复弹窗里勾了「开启快速修复」（消耗 1 个快速修复契约，
    立即修完）；`fix_guns` = {人形实例 id: 1}（值实测恒 1，本地移植忽略）。
    服务端口径（与客户端本地口径一致，重登不回涨）：
      · **人力/零件开工即扣**（客户端弹窗扣的就是开工扣，`fixcost.fix_cost`
        = 客户端 GetFixInformation 同式；快速修复同样扣）；
      · 快速 → `fix_end_time = now` **且立刻把 life 补满**，另扣 1 契约；
      · 普通 → `fix_end_time = now + fixcost.fix_duration`（客户端
        GetFixDuration 同式，实机互验 28627s 全中），到期由 settle_fixes 补满；
      · **写 `fix_act_info` 行**（重登后客户端 GameData::ReadUserInfo →
        FixAction::.ctor 重建槽位，schema 从 ctor 反汇编逐键定案）：
            {"fix_slot": <int 槽位>, "gun_with_user_id": <long 人形实例 id>,
             "start_time": <int epoch，必须写=fix_end_time，见 apply 内注释>}
        三键缺一 ctor 里 LitJson get_Item 返 null → NRE，必须都写；
        铁血(Sangvis)修复走 "sangvis_with_user_id"（本服无，不涉及）。
    注意：**只写 fix_end_time 不写 life 是修不好的**——客户端显示当前生命用的
    就是 L1 的 life（重登后 9A-91 仍显示 10/550 实证）。
    响应约定：明文 AuthCode 载荷 `[]`（`RequestFixGun::SuccessHandleData`
    = `WWW::get_text` → `CheckONE`，运行时 dump 反汇编实证；磁盘上该方法体是
    密文，必须 rtlit 读 /proc/pid/mem）。
    """
    try:
        if_quick = int(req.get("if_quick") or 0)
    except (TypeError, ValueError):
        if_quick = 0
    fix_guns = req.get("fix_guns")
    if not isinstance(fix_guns, dict) or not fix_guns:
        return []
    keys = {str(k) for k in fix_guns}

    def apply(l1):
        now = state.now()
        rows = [g for g in (l1.get("gun_with_user_info") or [])
                if str(g.get("id")) in keys]
        total_mp = total_part = 0
        slots = []
        for g in rows:
            gid = int(g.get("gun_id") or 0)
            lvl = int(g.get("gun_level") or 1)
            life = int(g.get("life") or 0)
            num = max(1, int(g.get("number") or 1))
            cost = fixcost.fix_cost(gid, lvl, num, life)
            if cost is None:
                cost = (0, 0)
            total_mp += cost[0]
            total_part += cost[1]
            if if_quick:
                g["fix_end_time"] = str(now)
                g["life"] = str(_gun_max_hp(g))
            else:
                dur = fixcost.fix_duration(gid, lvl, life, num)
                if dur is None:
                    dur = fixcost.fallback_duration(lvl)
                g["fix_end_time"] = str(now + dur)
                slot = _free_fix_slot(l1)
                if slot is not None:
                    # start_time 必须写到期时刻：客户端解析到修复行就把枪本地
                    # 满血（GetFixDuration 按 0 算），槽位倒计时 = start_time−now，
                    # 收枪时刻 = start_time。写开修时刻会让重登后 0 秒被秒收。
                    _fix_rows(l1).append({
                        "fix_slot": str(slot),
                        "gun_with_user_id": str(g.get("id")),
                        "start_time": str(now + dur),
                    })
                    slots.append(slot)
                else:
                    print("[fix] warn: no free fix slot for %s" % g.get("id"),
                          flush=True)
        if total_mp or total_part:
            state.add_wallet(l1, mp=-total_mp, part=-total_part)
        if if_quick and rows:
            state.add_item(l1, QUICK_FIX_ITEM, -len(rows))
        if rows:
            _quest_tick(l1, "fix", n=len(rows))
        return (len(rows), total_mp, total_part, slots)

    n, mp, part, slots = state.mutate(
        apply, "fixGuns: %s quick=%s" % (sorted(keys), if_quick))
    state.log_note("fixGuns: mp=-%d part=-%d slots=%s" % (mp, part, slots))
    print("[fix] fixGuns guns=%s n=%s quick=%s mp=-%d part=-%d slots=%s"
          % (sorted(keys), n, if_quick, mp, part, slots), flush=True)
    return []


def _complete_fix(l1, slot, pay):
    """把第 `slot` 号修复槽位立刻完成（pay=True 时扣 1 张快速修复契约）。

    槽位 → 人形 映射现在从 `fix_act_info` 行取（fix_slot 匹配）；行缺失
    （旧数据/槽位写满被跳过）时按 `fix_end_time` 升序取第 slot 个未完成的
    修复兜底——本地移植单槽位场景无歧义。
    """
    now = state.now()

    def finish(g):
        g["fix_end_time"] = str(now)
        g["life"] = str(_gun_max_hp(g))

    rows = _fix_rows(l1)
    hit = None
    for r in rows:
        try:
            if int(r.get("fix_slot") or 0) == slot:
                hit = r
                break
        except (TypeError, ValueError):
            continue
    if hit is not None:
        want = str(hit.get("gun_with_user_id"))
        for g in l1.get("gun_with_user_info") or []:
            if str(g.get("id")) == want:
                finish(g)
                break
        rows.remove(hit)
        if pay:
            state.add_item(l1, QUICK_FIX_ITEM, -1)
        return want or None
    pending = []
    for g in l1.get("gun_with_user_info") or []:
        try:
            end = int(g.get("fix_end_time") or 0)
        except (TypeError, ValueError):
            continue
        if end > now:
            pending.append((end, g))
    pending.sort(key=lambda t: t[0])
    if slot < 1 or slot > len(pending):
        return None
    g = pending[slot - 1][1]
    finish(g)
    if pay:
        state.add_item(l1, QUICK_FIX_ITEM, -1)
    return g.get("id")


def _fix_finish_impl(uid, req, pay):
    try:
        slot = int(req.get("fix_slot") or 1)
    except (TypeError, ValueError):
        slot = 1
    route = "Gun/quickFix" if pay else "Gun/fixFinish"
    gid = state.mutate(lambda l1: _complete_fix(l1, slot, pay),
                       "%s: slot=%s" % (route, slot))
    print("[fix] %s slot=%s gun=%s pay=%s" % (route, slot, gid, pay), flush=True)
    return []


@handler("Gun/quickFix")
def gun_quick_fix(uid, req):
    """极速修复第一步：付 1 张快速修复契约把该槽位的修复立刻完工。

    实抓（2026-10-05 16:13）：`{"fix_slot":1}`，与 `Gun/fixFinish` 同秒连发
    （顺序 quickFix → fixFinish），两条都过 CheckONE。**只有本条扣契约**——
    两条都扣会一次点击扣 2 张。
    响应约定：明文 AuthCode 载荷 `[]`。
    """
    return _fix_finish_impl(uid, req, pay=True)


@handler("Gun/fixFinish")
def gun_fix_finish(uid, req):
    """修复完工（槽位「快速修复」的第二步 / 普通修复到期领取）。

    实抓（2026-10-05 16:07 / 16:13）：`{"fix_slot":1}`。
    服务端口径：把第 `fix_slot` 号槽位的修复立刻完成（`fix_end_time=now`
    + life 补满 + 摘掉 fix_act_info 行），**不扣契约**（扣券在 `Gun/quickFix`；
    自然到期的领取本来也不该扣）。槽位→人形映射从 `fix_act_info` 行取，
    行缺失时按 `fix_end_time` 升序兜底。
    响应约定：明文 AuthCode 载荷 `[]`（实测错误弹窗实证）。
    """
    return _fix_finish_impl(uid, req, pay=False)


@handler("Index/fixUnbrokenTargets")
def index_fix_unbroken_targets(uid, req):
    """登录时客户端带的伤员盘点：`{"gun_with_user_ids":[...],
    "sangvis_with_user_ids":[...]}`（RequestFixUnbrokenGuns::Request 反汇编）。

    到期结算已由 Index/index 的 settle_fixes 在本请求之前做完；响应体
    **客户端不解析**——SuccessJsonHandleData(0x2b22674) 全程只按本地
    Squad/Gun 状态刷新受损名单，无任何 LitJson 调用（反汇编实证）。
    返回明文 `[]` 即可。
    """
    return []


class _SquadTrainReject(Exception):
    """state.mutate 会保存正常返回的回调。拒单必须在保存前退出。"""


def _train_positive(value):
    from .shop import _positive_count
    try:
        return _positive_count(value)
    except ValueError:
        raise _SquadTrainReject from None


@handler("Squad/train")
@handler("Squad/SquadTraining")
def squad_training(uid, req):
    """506 直接结算特种作战报告书。按整本计费，最后一本只加剩余经验。"""
    def apply(d):
        if not isinstance(req, dict):
            raise _SquadTrainReject
        key = _train_positive(req.get("squad_with_user_id"))
        num = _train_positive(req.get("num"))
        row = _book_target(d.get("squad_with_user_info"), key)
        if row is None:
            raise _SquadTrainReject

        # 5013 Squad_exp 的前两列为等级、累计经验。缺表时不能只扣书不升级。
        curve = _stc_zip_rows(5013)
        limit = _game_config_int("squad_lv_max", 100)
        per = _game_config_int("squad_spreport_exp", 3000)
        ratio = _game_config_int("squad_spreport_battery", 3)
        if (per <= 0 or ratio <= 0 or not curve or len(curve) != limit
                or any(len(r) < 2 or r[0] != i for i, r in enumerate(curve, 1))):
            raise _SquadTrainReject
        exp = _fi_int(row.get("squad_exp"), -1)
        lv = _fi_int(row.get("squad_level"))
        left = curve[-1][1] - exp
        power = (num + ratio - 1) // ratio
        if (not 1 <= lv < limit or exp < 0 or left <= 0 or num > (left + per - 1) // per
                or _item_num(d, ITEM_TRAIN_REPORT) < num or _item_num(d, SQUAD_BATTERY_ITEM) < power):
            raise _SquadTrainReject

        gain = min(left, num * per)
        total = exp + gain
        new_lv = max(r[0] for r in curve if r[1] <= total)
        state.add_item(d, ITEM_TRAIN_REPORT, -num)
        state.add_item(d, SQUAD_BATTERY_ITEM, -power)
        row["squad_exp"] = str(total)
        row["squad_level"] = str(max(lv, new_lv))
        _rb_tick(d, "consume_build_coin", n=power)
        _quest_tick(d, "squad_data_analyse")
        # set_exp 更新等级及属性，当前生命另由回包赋值。未证实回血规则，保留原值。
        resp = _squad_tables(d)
        resp.update({"real_cost_power": power, "real_cost_item": num,
                     "add_exp": gain, "life": _fi_int(row.get("life")),
                     "level": row["squad_level"], "exp": row["squad_exp"]})
        return resp

    try:
        return state.mutate(apply, "Squad/train")
    except _SquadTrainReject:
        # 506 成功分支无条件取四个整型键，走网关已有的明文错误出口。
        return {"__raw_text__": "error:202|训练失败，请检查重装部队、经验上限和物资数量。"}


@handler("Squad/trainGiveUp")
def squad_train_give_up(uid, req):
    """仅处理旧槽位。506 0x263aeec 按 item_506、item_46 的增量加回。"""
    def apply(d):
        if not isinstance(req, dict):
            raise _SquadTrainReject
        slot = _train_positive(req.get("train_slot"))
        acts = d.get("squad_train_act_info")
        if not isinstance(acts, list):
            raise _SquadTrainReject
        hits = [a for a in acts if isinstance(a, dict)
                and str(a.get("squad_train_slot", a.get("slot"))) == str(slot)]
        if len(hits) != 1:
            raise _SquadTrainReject
        act = hits[0]
        key = _train_positive(act.get("squad_with_user_id"))
        squad = _book_target(d.get("squad_with_user_info"), key)
        if squad is None or ("end_time" in act and _fi_int(act["end_time"]) <= state.now()):
            raise _SquadTrainReject

        # 仅采用服务端动作中成对记录的退款额或实扣额，不能信请求或从经验反推。
        if "item_506" in act or "item_46" in act:
            power = _train_positive(act.get("item_506"))
            books = _train_positive(act.get("item_46"))
        elif "real_cost_power" in act or "real_cost_item" in act:
            power = _train_positive(act.get("real_cost_power"))
            books = _train_positive(act.get("real_cost_item"))
        elif ("start_time" in act and "end_time" not in act and "is_quick" in act
              and _fi_int(act.get("add_exp")) == 1000 * _train_positive(act.get("num"))):
            # 旧模拟已发经验且扣的是胶囊和 coin1，清动作不能凭空增发 46 / 506。
            power = books = 0
        else:
            raise _SquadTrainReject
        if books:
            state.add_item(d, ITEM_TRAIN_REPORT, books)
            state.add_item(d, SQUAD_BATTERY_ITEM, power)
        acts.remove(act)
        resp = _squad_tables(d)
        resp.update({"item_506": power, "item_46": books, "add_exp": 0,
                     "life": _fi_int(squad.get("life"))})
        return resp

    try:
        return state.mutate(apply, "Squad/trainGiveUp")
    except _SquadTrainReject:
        return {"__raw_text__": "error:202|无法放弃训练，请检查槽位和训练记录。"}


@handler("Squad/trainFinish")
@handler("Squad/SquadTrainFinish")
def squad_train_finish(uid, req):
    """训练完成/领取（{train_slot, if_quick}）。放弃走独立的精确匹配与退款事务。

    槽位口径：**命中（slot 相等）即删，不命中删第一条**（防止 act 残留导致客户端
    重发）。唯一实抓（mission_bodies.log 10-11 18:49:18）是 {"train_slot":1,...}
    且带空格、疑为手工直连，1 基/0 基尚无客户端实证——**不要按 0 基去改别处**。

    响应键来自反汇编（2026-10-12）：
      · RequestSquadTrainFinish::SuccessJsonHandleData(0x263a918) 末尾
        json["life"].GetInt() → Squad::set_life；键缺失 get_Item 返回空引用直接
        抛异常，所以根必须带 life（取本次 act 行所属梯队的 life）。"""
    slot = str(int(req.get("train_slot") or req.get("skill_slot") or 0))

    def apply(d):
        acts = d.get("squad_train_act_info") or []
        if not isinstance(acts, list):
            d["squad_train_act_info"] = []
            return None
        row = next((a for a in acts if str(a.get("slot")) == slot), None)
        if row is None and acts:
            row = acts[0]
        d["squad_train_act_info"] = [a for a in acts if a is not row]
        return row

    row = state.mutate(apply, "Squad/SquadTrainFinish slot=%s" % slot)
    d = state.load()
    resp = _squad_tables(d)
    resp.update({"add_exp": int((row or {}).get("add_exp") or 0),
                 "item_500": 0, "item_46": 0})
    squad = _squad_row(d, (row or {}).get("squad_with_user_id")) if row else None
    if squad is not None:
        resp["life"] = squad.get("life")
    return resp


@handler("Squad/strengthen")
@handler("Squad/SquadStrengthen")
def squad_strengthen(uid, req):
    """梯队强化（{squad_with_user_id, strengthen_info:{属性: 数量}}）。
    本地移植口径：属性键直接对应 squad 行字段（damage/atk_speed/hit/def/...），
    按数量累加；胶囊消耗待实机校准（先不扣道具）。"""
    key = req.get("squad_with_user_id")
    info = req.get("strengthen_info") or {}
    if not isinstance(info, dict):
        info = {}

    def apply(d):
        row = _squad_row(d, key)
        if row is None:
            return None
        for k, v in info.items():
            if k in row:
                row[k] = str(int(row.get(k) or 0) + int(v))
        return row

    row = state.mutate(apply, "Squad/SquadStrengthen key=%s info=%s"
                       % (key, info))
    d = state.load()
    resp = _squad_tables(d)
    resp["squad_strengthen_info"] = info
    return resp


# ---------------------------------------------------------------- 重装部队技能训练（F 组）
#
# 契约（2026-10-14 反汇编：磁盘明文 + 运行中 dump 后 disasm，pid 28012）：
#   · 表：5006 StcSquad 的 skill1/skill2/skill3 列 = 技能组号
#     （tables2/_columns.json 第 33/34/35 列）；5001 StcBattle_skill_config 按
#     (skill_group_id, level) 每级一行 —— [3]=level、[40]=train_coin_type、
#     [41]=train_coin_number、[52]=skill_up_time（lv1..5 = 0、lv6..10 = 36000）。
#     落地为 data/stc/squad.json（5006 投影）与 data/stc/squad_skill.json（5001
#     投影，只留 5006 引用到的 40 个组、401 行）——原表 22430 行太大。
#   · 计时来源：SquadTrainingSkillConfirmPanelController::Init(0x39dbb40) →
#     GetUserSkillCfg(0x39ddcf8) → Skill::get_nextLevelSkillCfg(0x2cc23e4)，
#     textConsumeTime 直接显示该级的 skill_up_time。
#   · 训练币：同一面板 BattleSkillCfg::get_trainCoinType(0x29d4fac) /
#     get_trainCoinNumber(0x29d501c)，持有量走 GetUserCoin(type)(0x39ddb04)：
#     type 1/2/3 → UserInfo 的 +0x114/+0x118/+0x11c —— 三个连续 int 字段，
#     即 user_info.coin1/coin2/coin3（UserInfo 字段表里 coin1/coin2/coin3 相邻）。
#   · 电池：OnClickStart(0x39de358) 与 OnClickQuickFinish(0x39dde08) 都先
#     UserInfo::get_buildCoin(0x377fd54) 再 Data::GetSkillTrainingBatteryCost
#     (0x21bbe54) 比大小。get_buildCoin 尾部 = `mov w0,#0x1fa; b GameData::GetItem`
#     （0x1fa = 506）→ **电池就是道具 506**（5000 表 code 'Battery'）；
#     GetSkillTrainingBatteryCost 的实现 = Int32.Parse(Data::GetString(
#     'squad_skill_training_battery').Split(',')[type-1].Split(':')[1])
#     （revlit2 定位字面量 idx 9296 → slot 0x79adc68），本档该参数 =
#     "1:50,2:80,3:100"（data/stc/game_config_info.json）。
SQUAD_SKILL_ACT = "squad_skill_act_info"
SQUAD_BATTERY_ITEM = 506


def _squad_skill_group(squad_row, slot):
    """该梯队第 slot 个技能对应的 5001 组号（5006 行的 skillN 列）。"""
    sid = str(squad_row.get("squad_id") or "")
    for r in _stc_objs("squad"):
        if str(r.get("id")) == sid:
            return int(r.get("skill%d" % int(slot)) or 0)
    return 0


def _squad_skill_rows(group):
    """该组的 {level: 行}（data/stc/squad_skill.json）。"""
    out = {}
    for r in _stc_objs("squad_skill"):
        if str(r.get("skill_group_id")) == str(group):
            out[int(r.get("level") or 0)] = r
    return out


def _skill_battery_cost():
    """'1:50,2:80,3:100' → {1:50, 2:80, 3:100}（客户端 GetSkillTrainingBatteryCost 同口径）。"""
    out = {}
    for chunk in _game_config_str("squad_skill_training_battery").split(","):
        typ, _, cost = chunk.partition(":")
        if typ.strip().isdigit() and cost.strip().isdigit():
            out[int(typ.strip())] = int(cost.strip())
    return out


def _squad_skill_plan(group, cur_lv, to_lv):
    """训练计划：→ (秒数, {币种: 数量}, 电池数)。

    与客户端同构：逐级累加 5001 的 skill_up_time / train_coin_number（按币种分组），
    电池按每级 train_coin_type 查 game_config 的 squad_skill_training_battery。
    """
    rows = _squad_skill_rows(group)
    btab = _skill_battery_cost()
    secs, coins, batt = 0, {}, 0
    for lv in range(int(cur_lv) + 1, int(to_lv) + 1):
        r = rows.get(lv)
        if not r:
            continue
        secs += int(r.get("skill_up_time") or 0)
        ct = int(r.get("train_coin_type") or 0)
        cn = int(r.get("train_coin_number") or 0)
        if ct and cn:
            coins[ct] = coins.get(ct, 0) + cn
        if ct:
            batt += int(btab.get(ct) or 0)
    return secs, coins, batt


def _squad_skill_settle(d, act):
    """结算一条技能训练：把该梯队技能等级置到 to_level（幂等）。返回是否改了等级。"""
    if not isinstance(act, dict):
        return False
    row = _squad_row(d, act.get("squad_with_user_id"))
    slot = int(act.get("squad_skill_slot") or 0)
    to = int(act.get("to_level") or 0)
    if row is None or not slot or not to:
        return False
    field = "skill%d" % slot
    if int(row.get(field) or 0) >= to:
        return False
    row[field] = str(to)
    return True


def settle_squad_skill(d):
    """把到点的技能训练结算掉（置等级 + 清 act）。返回结算条数。幂等。"""
    acts = d.get(SQUAD_SKILL_ACT)
    if not isinstance(acts, dict) or not acts:
        return 0
    now = state.now()
    n = 0
    for k in list(acts.keys()):
        act = acts.get(k) or {}
        if int(act.get("end_time") or 0) > now:
            continue
        _squad_skill_settle(d, act)
        acts.pop(k, None)
        n += 1
    return n


def settle_squad_skill_now():
    """登录/进主界面路径的到点结算（没到点不写盘）。"""
    acts = l1().get(SQUAD_SKILL_ACT)
    if not isinstance(acts, dict) or not acts:
        return 0
    now = state.now()
    if not any(int((a or {}).get("end_time") or 0) <= now for a in acts.values()):
        return 0
    return state.mutate(settle_squad_skill, "settleSquadSkill: 到点技能训练结算")


@handler("Squad/upSkill")
@handler("Squad/SquadUpSkill")
def squad_up_skill(uid, req):
    """技能训练开始（{squad_with_user_id, skill_slot, skill, if_quick, to_level}）。
    本地移植口径（2026-10-14 改）：按 5001 表**计时**（end_time = now + Σ
    skill_up_time(当前等级+1..to_level)），开始时扣训练币 + 电池，
    **等级不在开始时生效**（由 finishSkill/quickSkill/登录结算置 to_level）。

    act 行 schema 定案（2026-10-12 G-S1 复核）：JSON 键是**服务端 snake_case**，
    不是 C# 字段名 id/slot/endTime/skill。证据：
      ① 官方服务端 Index/index 实况抓包的本表行 =
         {user_id, squad_with_user_id, skill, squad_skill_slot, end_time}
         （gfport/port/out/pull/index_live.json:81207）；
      ② 同族 SquadExpTrainingAction::.ctor(meta 67271) 反汇编实测读
         squad_with_user_id/squad_train_slot/end_time/add_exp，SquadFixAction::.ctor
         (meta 67287) 读 squad_fix_slot/end_time（tools/_m33verify/method_lits.py）；
      ③ GameData::ReadUserInfo(0x21183bc) 先 Contains 再 get_Item("squad_skill_act_info")
         并逐行 new SquadSkillAction + .ctor(row)；该 ctor 方法体在磁盘上加密
         （0x34feffc 起非 ARM64 字节），键名按 ①② 同构推断。

    响应根必须带 squad_skill_slot：RequestSquadUpSkill::SuccessJsonHandleData
    (0x263bfec) 先 JsonData::Contains(root,"squad_skill_slot")，不成立直接 ret
    (0x263c108)；成立后把**根 JsonData** 交给 SquadSkillAction::.ctor(0x34fefd0)
    （SquadExpTrainingAction::.ctor 的键集证明 ctor 直接读传入 JsonData 的键）。
    所以响应根 = 本次落账的 act 行，extra 的 squad_skill_act_info 整表保留无害。"""
    key = req.get("squad_with_user_id")
    slot = int(req.get("skill_slot") or 1)
    skill = int(req.get("skill") or 0)
    to_level = int(req.get("to_level") or 1)

    def apply(d):
        row = _squad_row(d, key)
        if row is None:
            return None
        field = "skill%d" % slot
        old = int(row.get(field) or 0)
        to = max(old, to_level)               # 不可降级
        group = _squad_skill_group(row, slot)
        secs, coins, batt = _squad_skill_plan(group, old, to)
        # 扣训练币（user_info.coinN，N = train_coin_type）与电池（道具 506）——
        # 与客户端 OnClickStart 的检查同源（见本节注释）。不足按持有点到为止并留痕。
        u = state.ui(d)
        for ct, need in sorted(coins.items()):
            have = int(u.get("coin%d" % ct) or 0)
            paid = min(have, need)
            if paid:
                state.add_res(d, **{"coin%d" % ct: -paid})
            if paid < need:
                state.log_note("Squad/upSkill 训练币 coin%d 不足：需 %d 有 %d，实扣 %d"
                               % (ct, need, have, paid))
        if batt:
            have_b = _item_num(d, SQUAD_BATTERY_ITEM)
            paid_b = min(have_b, batt)
            if paid_b:
                state.add_item(d, SQUAD_BATTERY_ITEM, -paid_b)
            if paid_b < batt:
                state.log_note("Squad/upSkill 电池(506) 不足：需 %d 有 %d，实扣 %d"
                               % (batt, have_b, paid_b))
        # 等级**不在开始时生效**：写 end_time = now + Σ skill_up_time，等级由
        # finishSkill / quickSkill / 登录结算置到 to_level。
        acts = d.setdefault(SQUAD_SKILL_ACT, {})
        if not isinstance(acts, dict):
            acts = d[SQUAD_SKILL_ACT] = {}
        acts[str(slot)] = {"user_id": str(row.get("user_id")
                                         or state.ui(d).get("id") or ""),
                           "squad_with_user_id": str(row.get("id")),
                           "skill": str(skill),
                           "squad_skill_slot": str(slot),
                           "end_time": str(state.now() + secs),
                           "to_level": str(to)}
        return acts[str(slot)]

    act = state.mutate(apply, "Squad/SquadUpSkill key=%s slot=%s lv=%s"
                       % (key, slot, to_level))
    if act is None:
        return {"error": "no squad"}
    d = state.load()
    resp = _squad_tables(d)
    if isinstance(act, dict):
        resp.update(act)      # 根 = act 行（客户端 ctor 直接读根）
    resp["skill_slot"] = slot
    resp["to_level"] = to_level
    return resp


@handler("Squad/finishSkill")
@handler("Squad/SquadFinishSkill")
def squad_finish_skill(uid, req):
    """技能训练完成（到点才结算：置等级=to_level + 清 act）。明文 ack []（见下）。"""
    return _squad_finish_skill_impl(uid, req, quick=False)


@handler("Squad/quickSkill")
def squad_quick_skill(uid, req):
    """技能训练极速完成（允许直接结算：不等 end_time）。明文 ack []。"""
    return _squad_finish_skill_impl(uid, req, quick=True)


def _squad_finish_skill_impl(uid, req, quick):
    """技能训练完成/极速完成的共同实现（2026-10-14 起按 end_time 判定）。

    响应必须是**明文 ack `[]`**（两道都在 gfserver.py 的 PLAIN_ACK_ROUTES）：
    RequestSquadFinishSkill::SuccessHandleData(0x2636ef0) 走 WWW::get_text →
    ConnectionController::CheckONE(0x27ab950)：AuthCode::Decode 出来的文本必须
    == "[]" 或 "1" 才继续（随后读请求对象自身字段、把本地梯队状态清 0，完全不解析
    响应体）；RequestSquadQuickSkill::SuccessHandleData(0x26388b8) 同构
    （0x2638970 同一 CheckONE 调用）。回整表 JSON 会走 CheckONE 失败 → 弹
    「程序运行错误！请重新登录！」并原地返回、本地 act 不清。

    槽位口径：客户端 finishSkill 的 skill_slot 跟着它本地 act 的 slot 走
    （实机抓到 {"skill_slot":1} 与落账键 "1" 精确命中）；找不到就取第一条兜底。
    """
    slot = str(int(req.get("skill_slot") or 0))

    def apply(d):
        acts = d.get(SQUAD_SKILL_ACT) or {}
        if not isinstance(acts, dict):
            d[SQUAD_SKILL_ACT] = {}
            return None
        if slot in acts:
            use = slot
        elif acts:
            use = sorted(acts.keys())[0]      # 客户端 slot 兜底（老行为）
        else:
            return None
        act = acts.get(use) or {}
        end = int(act.get("end_time") or 0)
        if not quick and end > state.now():
            return "early"                    # 未到点：act 与等级都不动
        _squad_skill_settle(d, act)
        acts.pop(use, None)
        return "quick" if quick else "done"

    res = state.mutate(apply, "Squad/%s slot=%s"
                       % ("quickSkill" if quick else "finishSkill", slot))
    if res == "early":
        state.log_note("Squad/finishSkill slot=%s 未到点，拒绝结算（act 保留）" % slot)
    return []


@handler("Squad/SquadChipStrengthen")
def squad_chip_strengthen(uid, req):
    """芯片强化（{user_id, chip_with_user_id, foods:[...]}）。

    2026-10-19 收归实现（S8）：旧实现无条件 +100/个、不删 foods、不升级、
    不封顶。现在按 game_config 的系数计算（**公式为推断值**）：
      · 同色：basic_ratio[food] * indeed_ratio[target] + same_color_bonus
      · 异色：basic_ratio[food] * indeed_ratio[target] * change_ratio
    吃掉的食物从 chip_with_user_info 删除；目标芯片按
    squad_chip_max_lv=20 升级/封顶。响应补齐反汇编实证的
    lock_chips/unlock_chips/chips/foods/is_cost_item16/cost_item16_num。
    """
    chip_key = str(req.get("chip_with_user_id") or req.get("chip_id") or "")
    foods = req.get("foods") or []
    if isinstance(foods, dict):
        foods = list(foods.keys())
    if not isinstance(foods, list):
        foods = []
    foods = [str(f) for f in foods]
    try:
        cost16_num = int(req.get("cost_item16_num") or 0)
    except (TypeError, ValueError):
        cost16_num = 0

    def apply(d):
        chips = _chip_rows(d)
        row = chips.get(chip_key)
        if row is None:
            return {"why": "no-chip", "add": 0, "eaten": []}
        basic = _chip_cfg_map("squad_chip_exp_basic_ratio")
        indeed = _chip_cfg_map("squad_chip_exp_indeed_ratio")
        try:
            change = float(_game_config_str("squad_chip_exp_change_ratio",
                                            "0.8") or 0.8)
        except ValueError:
            change = 0.8
        bonus = _game_config_int("squad_chip_same_color_bonus", 120)
        target_color = _chip_color(chip_key)
        add_exp = 0
        eaten = []
        for f in foods:
            if f == chip_key or f not in chips:
                continue
            fc = _chip_color(f)
            base = basic.get(fc, 100)
            mult = indeed.get(target_color, 1)
            gain = base * mult
            if fc == target_color:
                gain += bonus
            else:
                gain = int(gain * change)
            add_exp += gain
            chips.pop(f, None)
            eaten.append(f)
        _chip_add_exp(row, add_exp)
        # 任务进度：梯队芯片强化（5189 squad_eat_chip「吃掉芯片换经验」）。
        # 只有真的吃到至少一枚（eaten 非空）才算一次，空提交不记。
        if eaten:
            _quest_tick(d, "squad_eat_chip")
            _rb_tick(d, "squad_eat_chip_num", n=len(eaten))
        return {"why": "", "add": add_exp, "eaten": eaten}

    res = state.mutate(apply, "Squad/SquadChipStrengthen chip=%s foods=%s"
                             % (chip_key, foods))
    if not isinstance(res, dict):
        res = {"why": "err", "add": 0, "eaten": []}
    if res.get("why"):
        state.log_note("Squad/SquadChipStrengthen 未落账 chip=%s 原因=%s"
                       % (chip_key, res["why"]))
    d = state.load()
    out = _chip_payload(d)
    out.update({"chip_add_exp": int(res.get("add") or 0),
                "foods": res.get("eaten") or [],
                "is_cost_item16": bool(cost16_num),
                "cost_item16_num": cost16_num})
    return out


# ================================================================ A3b 重装部队（Squad/）扩展端点
# 本段 11 条路由的 URL 字面量来自 tools/_simrecon_requrls_map.out
# （static+0x40 addSquad / 0x48 upSquadStar / 0x80 addSquadProgress /
#   0x88 addUpStartProgress / 0x90 startUpStart / 0x98 cancelUpStart /
#   0xa0 finishUpStart / 0xa8 speedUpStar / 0xb0 researchUp / 0x10 fixFinish /
#   0x18 fixSquads）。
# 与 A3 的区别：这 11 条的**请求键全部无实证**——keyscan 在这些
# SuccessJsonHandleData 的 midx 上要么无键输出（110216/110213/110228/110259/
# 110319/110287），要么只读出 UI 资源路径（110206 的 'Pics/Vehicle/Unlock_' 与
# '.png'），要么方法体 tail call 到 Lua 桥、C# 侧根本不解析响应体
# （110271 va=0x395da7c / 110267 va=0x395d5f4 / 110319 va=0x4c85a7c）。
# 因此一律按「最小安全骨架」处理：
#   · 请求键按**语义候选**读取（_squad_req_key / _squad_req_ids），读不到就不
#     落账、只回整表——绝不按 C# 字段名臆造 JSON 键（docs/M33_nine_issues.md:303
#     实证 C# 字段名≠JSON 键名）；
#   · 响应统一套 _squad_tables（handlers.py:15054），再按需补本段新增的 act 表键；
#   · Squad/fixFinish 与 Squad/researchUp 是明文 ack，handler 必须 return []，
#     且要由接线脚本加进 gfserver.PLAIN_ACK_ROUTES（本文件不改 gfserver.py）。

SQUAD_RANK_MAX = 5        # 升星上限的**观测值**：存档 11 支梯队 rank 均为 5，
                          # docs/M33_nine_issues.md:908 记「星已满」；不是静态表值
                          # （data/stc/squad.json 只有 id/skill1..3）
SQUAD_RANK_SEC_DEFAULT = 0  # 升星时长占位：data/stc/game_config_info.json 里
                            # 没有 squad 升星时长键（只有 fix_time_squad_* / 
                            # squad_training_time_limit 等无关项）→ 取 0（立即到点）


def _squad_fix_rows(d):
    """squad_fix_act_info 行列表。

    行 schema：squad_fix_slot / end_time 由 SquadFixAction::.ctor(meta 67287)
    反汇编实证（docs/M33_nine_issues.md:307，读 squad_fix_slot/end_time）；
    squad_with_user_id 按同族 squad_skill_act_info 行的键名同构补写
    （handlers.squad_up_skill 的 act 行，docs/M33_nine_issues.md:303-310）。"""
    rows = d.setdefault("squad_fix_act_info", [])
    if not isinstance(rows, list):
        rows = d["squad_fix_act_info"] = []
    return rows


def _squad_fix_slot_free(d):
    """第一个空闲维修槽位（1..game_config squad_fix_slots），满了回 None。"""
    used = set()
    for r in _squad_fix_rows(d):
        try:
            used.add(int(r.get("squad_fix_slot") or r.get("fix_slot") or 0))
        except (TypeError, ValueError):
            pass
    cap = _game_config_int("squad_fix_slots", 4)     # 本档 = 4
    for s in range(1, max(1, cap) + 1):
        if s not in used:
            return s
    return None


def _squad_req_key(req):
    """请求里的梯队定位键（行 id 或 squad_id）。

    JSON 键名无实证（契约 requestKeys 为空；clsfields 给的 squad/squadId 是
    C# 字段名）→ 按语义候选依次试读，读不到回 None，调用方据此只回整表。
    候选顺序里 squad_with_user_id 优先（同族 act 行的服务端键名，
    docs/M33_nine_issues.md:303），'id' 放最后仅作兜底（可能是 user id，
    命中与否由 _squad_row 校验）。"""
    if not isinstance(req, dict):
        return None
    for k in ("squad_with_user_id", "squad_id", "squadId", "squad", "id"):
        v = req.get(k)
        if v is None or isinstance(v, (dict, list)):
            continue
        if str(v) not in ("", "0", "None"):
            return v
    return None


def _squad_req_ids(req):
    """请求里的梯队实例 id 列表（维修/升星的 listFixAction 族）。

    兼容裸数组 / {id: n} 对象 / 单值 / 元素为 SquadFixAction 对象四种形状
    （Vehicle/fix 的 _vehicle_req_ids handlers.py:29725 同口径）。键名无实证
    （clsfields 是 C# 的 listFixAction/slot）→ 全部候选并列试读。"""
    if not isinstance(req, dict):
        return []
    for key in ("listFixAction", "fix_slot_list", "fix_slot",
                "squad_with_user_ids", "squad_list", "squads",
                "squad_with_user_id", "squad_id", "squad", "slot"):
        raw = req.get(key)
        if raw is None:
            continue
        if isinstance(raw, list):
            vals = list(raw)
        elif isinstance(raw, dict):
            vals = list(raw.keys()) + list(raw.values())
        else:
            vals = [raw]
        out = []
        for v in vals:
            if isinstance(v, dict):
                picked = None
                for kk in ("squad_with_user_id", "squad_id", "id"):
                    if v.get(kk) is not None:
                        picked = v.get(kk)
                        break
                if picked is None:
                    continue
                v = picked
            elif isinstance(v, list):
                continue
            try:
                iv = int(v)
            except (TypeError, ValueError):
                continue
            if iv:
                out.append(iv)
        if out:
            return out
    return []


def _squad_req_quick(req):
    """请求里的「快速完成」标志（键名无实证：clsfields 是 C# 的 isQuick）。"""
    if not isinstance(req, dict):
        return 0
    for k in ("if_quick", "isQuick", "is_quick", "quick"):
        if k in req:
            return 1 if _fi_int(req.get(k), 0) else 0
    return 0


def _squad_static_ids():
    """data/stc/squad.json 的合法 squad_id 集合（缺表回空集）。"""
    out = set()
    for r in _stc_objs("squad"):
        try:
            out.add(int(r.get("id")))
        except (TypeError, ValueError):
            continue
    return out


def _squad_new_row(d, squad_id):
    """新建一行 squad_with_user_info。

    字段集照抄存档/官方基线里既有行的键集
    （tools/savepack/official_baseline.json 的 squad_with_user_info 行：
    id/user_id/squad_id/squad_exp/squad_level/rank/advanced_level/life/
    cur_def/ammo/mre/assist_*/damage/atk_speed/hit/def/skill1..3/
    current_rank_progress/rank_end_time/current_adv_progress）；
    数值取**最小骨架**（等级 1、经验 0、rank 1、life 0…）——契约未实证，
    实机验证后再定形。skill1..3 取静态表 data/stc/squad.json 的对应行。
    """
    squads = d.get("squad_with_user_info")
    if not isinstance(squads, dict):
        squads = d["squad_with_user_info"] = {}
    proto = {}
    for r in squads.values():
        if isinstance(r, dict) and r:
            proto = r
            break
    row = dict((k, "0") for k in proto)
    if not row:
        row = {"id": "0", "user_id": "0", "squad_id": "0", "squad_exp": "0",
               "squad_level": "0", "rank": "0", "advanced_level": "0",
               "life": "0", "cur_def": "0", "ammo": "0", "mre": "0",
               "skill1": "0", "skill2": "0", "skill3": "0",
               "current_rank_progress": "0", "rank_end_time": "0",
               "current_adv_progress": "0"}
    best = 0
    for k, r in squads.items():
        try:
            best = max(best, int((r or {}).get("id") or k or 0))
        except (TypeError, ValueError, AttributeError):
            continue
    row["id"] = str(best + 1)
    row["user_id"] = str(state.ui(d).get("id") or "")
    row["squad_id"] = str(squad_id)
    row["squad_level"] = "1"
    row["rank"] = "1"
    row["life"] = "0"
    for k in ("squad_exp", "advanced_level", "current_rank_progress",
              "rank_end_time", "current_adv_progress"):
        row[k] = "0"
    for r in _stc_objs("squad"):
        if str(r.get("id")) == str(squad_id):
            for i in (1, 2, 3):
                if r.get("skill%d" % i) is not None:
                    row["skill%d" % i] = str(r.get("skill%d" % i))
            break
    return row


def _squad_fix_duration(row):
    """重装部队维修时长（秒）。

    契约要求复用 Gun/fixGuns 的计时口径（fixcost.fix_duration），但
    squad_with_user_info 行**没有 gun_id**，而 fixcost 的表按 gun_id 索引
    （fixcost.gun_type_of → data 的 guns 表）。直接传 squad_id（1..11）会命中
    同号**人形**行、算出别人的时长——所以这里传 0 强制表查失败，退到
    fixcost.fallback_duration(squad_level)（= max(60, level*300)）。
    契约未实证，实机验证后再定形。"""
    lvl, life = 1, 0
    try:
        lvl = int(row.get("squad_level") or 1)
        life = int(row.get("life") or 0)
    except (TypeError, ValueError):
        pass
    dur = fixcost.fix_duration(0, lvl, life, 1)
    if dur is None:
        dur = fixcost.fallback_duration(lvl)
    return max(0, int(dur))


def _squad_complete_fix(d, slot):
    """把第 slot 号重装部队维修槽位立刻完成（摘 act 行 + life 补满）。

    槽位 → 梯队映射从 squad_fix_act_info 行的 squad_with_user_id 取；槽位号
    对不上时按 end_time 升序取第 slot 条兜底（同 _complete_fix handlers.py:16884
    口径）。返回被修完的梯队 squad_id（或 None）。
    life 写 FIX_LIFE_FULL 大数哨兵：这是**人形**实证过的口径（handlers.py:16603
    注释：客户端显示时把 life 截到上限）；重装部队的上限未实证，实机验证后
    再定形。"""
    rows = _squad_fix_rows(d)
    hit = None
    for r in rows:
        try:
            if int(r.get("squad_fix_slot") or r.get("fix_slot") or 0) == slot:
                hit = r
                break
        except (TypeError, ValueError):
            continue
    if hit is None:
        pending = []
        for r in rows:
            try:
                pending.append((int(r.get("end_time") or 0), r))
            except (TypeError, ValueError):
                continue
        pending.sort(key=lambda t: t[0])
        if slot < 1 or slot > len(pending):
            return None
        hit = pending[slot - 1][1]
    row = _squad_row(d, hit.get("squad_with_user_id"))
    rows.remove(hit)
    if row is None:
        return None
    row["life"] = str(FIX_LIFE_FULL)
    return str(row.get("squad_id"))


@handler("Squad/addSquad")
def squad_add_squad(uid, req):
    """梯队新增/解锁（RequestSquadAdd.SuccessJsonHandleData midx=110206
    meta=95362）。

    信封：'#'+gzip JSON（方法名以 SuccessJsonHandleData 结尾，按项目判据
    docs/M33_nine_issues.md:303）。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:7 static+0x40。
    请求键：**无实证**（keyscan 110206 只读出 UI 资源路径
    'Pics/Vehicle/Unlock_' 与 '.png'；clsfields RequestSquadAdd 的 info/squad
    是 C# 字段名，不作 JSON 键）→ 按 _squad_req_key 的语义候选读取。
    响应键：squad_with_user_info 整表（客户端 UI 靠整表替换刷新，契约 reuse 段 +
    _squad_tables handlers.py:15054）+ squad_unlock_with_user_info。
    落账：在 squad_with_user_info 新增一行（_squad_new_row：字段集照抄既有行，
    数值取最小骨架）；已存在同 squad_id 的行时幂等返回，不重复建。
    """
    sid = _squad_req_key(req)
    if sid is not None:
        def apply(d):
            squads = d.get("squad_with_user_info")
            if not isinstance(squads, dict):
                squads = d["squad_with_user_info"] = {}
            for r in squads.values():
                if not isinstance(r, dict):
                    continue
                if (str(r.get("squad_id")) == str(sid)
                        or str(r.get("id")) == str(sid)):
                    return str(r.get("squad_id"))
            # 静态表非空时只接受表内 squad_id，避免把误读的 user id 建成梯队
            valid = _squad_static_ids()
            try:
                if valid and int(sid) not in valid:
                    return None
            except (TypeError, ValueError):
                return None
            row = _squad_new_row(d, sid)
            squads[str(row["id"])] = row
            return str(row.get("squad_id"))

        got = state.mutate(apply, "Squad/addSquad squad=%s" % sid)
        print("[squad] addSquad squad=%s -> %s" % (sid, got), flush=True)
    d = state.load()
    resp = _squad_tables(d)
    resp["squad_unlock_with_user_info"] = d.get("squad_unlock_with_user_info", [])
    return resp


@handler("Squad/addSquadProgress")
def squad_add_squad_progress(uid, req):
    """解锁进度推进（RequestSquadAddUnLockProgress.SuccessJsonHandleData
    midx=110216 meta=95389）。

    信封：'#'+gzip JSON（方法名判据）。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:15 static+0x80；类映射按「URL 槽位 0x80-0xa8
    六连 ↔ meta 声明顺序 95387-95407 逐条对齐」定（契约 addSquadProgress 条，
    同表 0x40-0x78 八连已被 handlers.py 的 addSquad/upSquadStar/train/…/quickSkill
    全命中，位置映射可信）。
    请求键：**无实证**（keyscan 110216 无键输出；clsfields 的
    squadInfoId/squadPieceCost/advanceDataCellCost/squadUnLock 是 C# 字段名）
    → 梯队用 _squad_req_key，增量读 num/progress/add，缺省取 game_config
    squad_piece_to_data（本档 = 50）。
    响应键：_squad_tables + squad_unlock_with_user_info 整表。
    落账：l1['squad_unlock_with_user_info'] 行的 current_progress（行 schema
    已由存档实证：current_progress/squad_id/user_id，本档 2 行）。
    """
    sid = _squad_req_key(req)
    add = _fi_int(req.get("num") or req.get("progress") or req.get("add"), 0)
    if add <= 0:
        add = _game_config_int("squad_piece_to_data", 50)
    if sid is not None:
        def apply(d):
            rows = d.get("squad_unlock_with_user_info")
            if not isinstance(rows, list):
                rows = d["squad_unlock_with_user_info"] = []
            target = _squad_row(d, sid)
            want = str(target.get("squad_id")) if target else str(sid)
            hit = None
            for r in rows:
                if isinstance(r, dict) and str(r.get("squad_id")) == want:
                    hit = r
                    break
            if hit is None:
                hit = {"user_id": str(state.ui(d).get("id") or ""),
                       "squad_id": want, "current_progress": "0"}
                rows.append(hit)
            hit["current_progress"] = str(int(hit.get("current_progress") or 0)
                                          + add)
            return hit["current_progress"]

        got = state.mutate(apply, "Squad/addSquadProgress squad=%s +%s"
                           % (sid, add))
        print("[squad] addSquadProgress squad=%s +%s -> %s"
              % (sid, add, got), flush=True)
    d = state.load()
    resp = _squad_tables(d)
    resp["squad_unlock_with_user_info"] = d.get("squad_unlock_with_user_info", [])
    return resp


@handler("Squad/addUpStartProgress")
def squad_add_up_start_progress(uid, req):
    """升星进度增加（RequestSquadAddPromotionProgress.SuccessJsonHandleData
    midx=110213 meta=95392）。

    信封：'#'+gzip JSON。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:16 static+0x88；类映射见 addSquadProgress
    条的六连位置对齐（语义「增加升星进度」= AddPromotionProgress）。
    请求键：**无实证**（keyscan 110213 无键输出，磁盘方法体密文/仅委托；
    clsfields 的 squadId/squadPieceCost/advanceDataCellCost 是 C# 字段名）
    → 梯队用 _squad_req_key，增量读 num/progress/add，缺省 squad_piece_to_data。
    响应键：_squad_tables。
    落账：l1['squad_with_user_info'][<行>]['current_rank_progress']
    （存档实证该字段存在，值 '0'）。
    """
    sid = _squad_req_key(req)
    add = _fi_int(req.get("num") or req.get("progress") or req.get("add"), 0)
    if add <= 0:
        add = _game_config_int("squad_piece_to_data", 50)
    if sid is not None:
        def apply(d):
            row = _squad_row(d, sid)
            if row is None:
                return None
            row["current_rank_progress"] = str(
                int(row.get("current_rank_progress") or 0) + add)
            return row["current_rank_progress"]

        got = state.mutate(apply, "Squad/addUpStartProgress squad=%s +%s"
                           % (sid, add))
        print("[squad] addUpStartProgress squad=%s +%s -> %s"
              % (sid, add, got), flush=True)
    return _squad_tables(state.load())


@handler("Squad/cancelUpStart")
def squad_cancel_up_start(uid, req):
    """取消升星（RequestSquadCancelPromotion.SuccessJsonHandleData midx=110228
    meta=95398）。

    信封：'#'+gzip JSON。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:18 static+0x98；类映射见 addSquadProgress
    条的六连位置对齐。keyscan 110228 唯一命中 'FinishCover'（UI 文案，非响应键）；
    clsfields 字段仅 squadId。
    请求键：无实证 → _squad_req_key。
    响应键：_squad_tables。
    落账：rank_end_time 归 '0'，current_rank_progress 归 '0'（存档实证两字段
    存在）。**进度回滚口径未实证**：官方是否退还升星材料未知，本实现只清进度
    不补材料——实机验证后再定形。
    """
    sid = _squad_req_key(req)
    if sid is not None:
        def apply(d):
            row = _squad_row(d, sid)
            if row is None:
                return None
            row["rank_end_time"] = "0"
            row["current_rank_progress"] = "0"
            return str(row.get("squad_id"))

        got = state.mutate(apply, "Squad/cancelUpStart squad=%s" % sid)
        print("[squad] cancelUpStart squad=%s -> %s" % (sid, got), flush=True)
    return _squad_tables(state.load())


@handler("Squad/finishUpStart")
def squad_finish_up_start(uid, req):
    """升星结算（RequestSquadPromotionSuccess.SuccessJsonHandleData midx=110271
    meta=95402）。

    信封：'#'+gzip JSON。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:19 static+0xa0；类映射见 addSquadProgress
    条的六连位置对齐（语义「升星结算」= PromotionSuccess）。反汇编 110271
    （va=0x395da7c）tail call 到 Lua 桥，C# 侧不解析响应体；keyscan 无有效键；
    clsfields 字段仅 squadId。
    请求键：无实证 → _squad_req_key。
    响应键：_squad_tables。
    落账：rank +1（封顶 SQUAD_RANK_MAX，观测值见常量注释）、
    current_rank_progress 归 0、rank_end_time 归 0（存档字段实证）。
    """
    sid = _squad_req_key(req)
    if sid is not None:
        def apply(d):
            row = _squad_row(d, sid)
            if row is None:
                return None
            rank = int(row.get("rank") or 0)
            row["rank"] = str(min(rank + 1, SQUAD_RANK_MAX))
            row["current_rank_progress"] = "0"
            row["rank_end_time"] = "0"
            return row["rank"]

        got = state.mutate(apply, "Squad/finishUpStart squad=%s" % sid)
        print("[squad] finishUpStart squad=%s -> rank %s" % (sid, got), flush=True)
    return _squad_tables(state.load())


@handler("Squad/fixFinish")
def squad_fix_finish(uid, req):
    """重装部队维修完工（RequestSquadFinishFix.SuccessHandleData midx=110259
    meta=95416）。

    信封：**明文 ack**（SuccessHandleData = WWW::get_text → CheckONE，只认
    '1'/'[]'；双重独立佐证 server/gfserver.py:939-946 的注释 +
    docs/M33_nine_issues.md:882-886）。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:1 static+0x10。
    请求键：**无实证**（keyscan 110259 无键输出；clsfields 的 slot/listFixAction
    是 C# 字段名，且 docs/M33_nine_issues.md:307 实证 SquadFixAction::.ctor 读
    squad_fix_slot/end_time 是 **act 行键**而非请求键）→ 槽位按
    _squad_req_ids 的语义候选读取，缺省 1。
    响应：**必须 return []**（明文，不带 '#'、不 gzip），并须由接线脚本把
    'Squad/fixFinish' 加进 gfserver.PLAIN_ACK_ROUTES。
    落账：复用 _fix_finish_impl handlers.py:16934 的同构实现
    （_squad_complete_fix），操作 l1['squad_fix_act_info']：摘 act 行 + life 补满。
    """
    slots = _squad_req_ids(req)
    slot = slots[0] if slots else 1
    got = state.mutate(lambda d: _squad_complete_fix(d, slot),
                       "Squad/fixFinish slot=%s" % slot)
    print("[squad] fixFinish slot=%s -> squad %s" % (slot, got), flush=True)
    return []


@handler("Squad/fixSquads")
def squad_fix_squads(uid, req):
    """重装部队维修开始（RequestSquadBeginFix.SuccessJsonHandleData midx=110222
    meta=95413）。

    信封：'#'+gzip **JSON**（与 Gun/fixGuns 的明文 ack 不同，勿照抄信封）。
    证据来源：URL 字面量 tools/_simrecon_requrls_map.out:2 static+0x18；
    docs/M33_nine_issues.md:902 明写「P1 维修台三连：Squad/fixSquads（BeginFix，
    JSON）」。
    请求键：**无实证**（clsfields 的 isQuick/listFixAction/costMp/costPart/
    costQuickFix 是 C# 字段名；keyscan 110221/110222 均无键输出）→ 快速标志用
    _squad_req_quick，梯队列表用 _squad_req_ids。
    响应键：_squad_tables + squad_fix_act_info 整表（本档该表当前为 []，
    存档实证 save-2184747-20261112.gfsave.zip 的 l1.json）。
    落账：squad_fix_act_info 行 {squad_fix_slot, squad_with_user_id, end_time}
    （前两键由 SquadFixAction::.ctor meta 67287 实证，docs/M33_nine_issues.md:307；
    squad_with_user_id 按同族 squad_skill_act_info 行同构补写）；快速修复直接
    life 补满。**成本不扣**：重装部队行无 gun_id，fixcost.fix_cost 按 gun_id
    索引，传 squad_id 会串到同号人形行 → 传 0 强制 None（同 Vehicle/fix 的
    「成本不扣」口径，handlers.py:29950）。
    """
    if_quick = _squad_req_quick(req)
    ids = _squad_req_ids(req)
    now = state.now()

    def apply(d):
        made = 0
        for iid in ids:
            row = _squad_row(d, iid)
            if row is None:
                continue
            slot = _squad_fix_slot_free(d)
            if slot is None:
                print("[squad] warn: no free fix slot for %s" % iid, flush=True)
                break
            end = now if if_quick else now + _squad_fix_duration(row)
            if if_quick:
                row["life"] = str(FIX_LIFE_FULL)
            _squad_fix_rows(d).append({
                "squad_fix_slot": str(slot),
                "squad_with_user_id": str(row.get("id")),
                "end_time": str(end),
            })
            made += 1
        return made

    made = state.mutate(apply, "Squad/fixSquads quick=%s ids=%s"
                        % (if_quick, ids))
    print("[squad] fixSquads quick=%s ids=%s -> %s rows"
          % (if_quick, ids, made), flush=True)
    d = state.load()
    resp = _squad_tables(d)
    resp["squad_fix_act_info"] = d.get("squad_fix_act_info", [])
    return resp


@handler("Squad/researchUp")
def squad_research_up(uid, req):
    """科技研究升级（RequestSquadResearchUp.SuccessHandleData midx=110287
    meta=94747）。

    信封：**明文 ack**（SuccessHandleData = WWW::get_text → CheckONE，只认
    '1'/'[]'；双重独立佐证 server/gfserver.py:939-946 +
    docs/M33_nine_issues.md:882-886）。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:21 static+0xb0 与 :23 static+0xc0
    （同一 slot 0x7ae5810 声明两次；中间 0xb8 是 'Index/buyerAge'，对应
    docs/M33_nine_issues.md:889 所述「RequestSquadAddIteration 无独立路由字面量」）。
    请求键：无实证（keyscan 110287 无键输出；clsfields 仅 squad）。
    响应键：**无**——明文 ack，响应体是空 JSON 数组 []，不带 '#'、不 gzip，
    无任何 JSON 键（CheckONE 只校验解密结果 == '[]'）。
    **最小安全骨架**：回 [] 过 CheckONE，不落账——docs/M33_nine_issues.md:906-907
    记「静态只定位到 UGUIPrefabs/Squad/ScientificResearch* prefab，未定位到发送
    按钮」，落账口径实机验证后再定形。须由接线脚本把 'Squad/researchUp' 加进
    gfserver.PLAIN_ACK_ROUTES。
    """
    return []


@handler("Squad/speedUpStar")
def squad_speed_up_star(uid, req):
    """快速升星（RequestSquadPromotionQuick.SuccessJsonHandleData midx=110267
    meta=95406）。

    信封：'#'+gzip JSON。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:20 static+0xa8；类映射见 addSquadProgress
    条的六连位置对齐（语义「快速升星」= PromotionQuick）。反汇编 110267
    （va=0x395d5f4）tail call 到 Lua 桥，C# 侧不解析响应体；clsfields 字段
    squadId/costQuickItem。
    请求键：无实证 → _squad_req_key。
    响应键：_squad_tables。
    落账：立即升星（同 finishUpStart：rank+1 封顶、current_rank_progress 归 0、
    rank_end_time 归 0）。**不扣快速券**：升星券的 item id 无实证（存档里
    item 4 = 快速修复、item 8 = 快速训练都已另有归属），按「不要编造字段值」
    先不扣，实机验证后再定形。
    """
    sid = _squad_req_key(req)
    if sid is not None:
        def apply(d):
            row = _squad_row(d, sid)
            if row is None:
                return None
            rank = int(row.get("rank") or 0)
            row["rank"] = str(min(rank + 1, SQUAD_RANK_MAX))
            row["current_rank_progress"] = "0"
            row["rank_end_time"] = "0"
            return row["rank"]

        got = state.mutate(apply, "Squad/speedUpStar squad=%s" % sid)
        print("[squad] speedUpStar squad=%s -> rank %s" % (sid, got), flush=True)
    return _squad_tables(state.load())


@handler("Squad/startUpStart")
def squad_start_up_start(uid, req):
    """开始升星（RequestSquadStartPromotion.SuccessJsonHandleData midx=110293
    meta=95395）。

    信封：'#'+gzip JSON——结论取自方法名后缀（该 midx 在 keyscan 报
    'no VA (encrypted/absent)'，无法反汇编确认）。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:17 static+0x90；类映射见 addSquadProgress
    条的六连位置对齐（语义「开始升星」= StartPromotion）。clsfields 字段仅 squadId。
    请求键：无实证 → _squad_req_key。
    响应键：_squad_tables。
    落账：rank_end_time = now + 升星时长。**升星时长无表可查**
    （data/stc/game_config_info.json 无 squad 升星时长键）→ 取
    SQUAD_RANK_SEC_DEFAULT = 0（立即到点）；契约未实证，实机验证后再定形。
    """
    sid = _squad_req_key(req)
    if sid is not None:
        def apply(d):
            row = _squad_row(d, sid)
            if row is None:
                return None
            row["rank_end_time"] = str(state.now() + SQUAD_RANK_SEC_DEFAULT)
            return row["rank_end_time"]

        got = state.mutate(apply, "Squad/startUpStart squad=%s" % sid)
        print("[squad] startUpStart squad=%s -> end %s" % (sid, got), flush=True)
    return _squad_tables(state.load())


@handler("Squad/upSquadStar")
def squad_up_squad_star(uid, req):
    """升星（RequestSquadUpStar.SuccessJsonHandleData midx=110319 meta=95366）。

    信封：'#'+gzip JSON。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:8 static+0x48；类名直配 RequestSquadUpStar
    （meta 95364-95366）。反汇编 110319（va=0x4c85a7c）tail call 到 0x4c88b04，
    后者是 Lua 桥（0x1d3dfd4），C# 侧不解析响应体；keyscan 110319 无键输出；
    clsfields 字段仅 squad。
    请求键：无实证 → _squad_req_key。
    响应键：_squad_tables 整表（非空 dict）。docs/M33_nine_issues.md:908 记
    「upSquadStar：星已满，且 SuccessJsonHandleData 非数组会静默 return、UI 不
    刷新」——本实现按契约回非空 dict，刷新行为待实机验证。
    落账：squad_with_user_info 行的 rank +1（封顶 SQUAD_RANK_MAX）。
    """
    sid = _squad_req_key(req)
    if sid is not None:
        def apply(d):
            row = _squad_row(d, sid)
            if row is None:
                return None
            rank = int(row.get("rank") or 0)
            row["rank"] = str(min(rank + 1, SQUAD_RANK_MAX))
            return row["rank"]

        got = state.mutate(apply, "Squad/upSquadStar squad=%s" % sid)
        print("[squad] upSquadStar squad=%s -> rank %s" % (sid, got), flush=True)
    return _squad_tables(state.load())


# ================================================================ A4 装备开发
# 线格式（反汇编）：StartEquipmentDevelop {mp,ammo,mre,part,build_slot,input_level}
#   GetAllDevelopEquipment {is_cost_item3}
#   BatchDevelopEquipment  {mp,ammo,mre,part,input_level,build_quick,build_multi,build_heavy}
# 响应键：equip_id（客户端拿它查表起倒计时）等。act 行 schema 照抄 L1 里已有的
# develop_equip_act_info 样本（dict 键=slot）。

EQUIP_CONTRACT_ITEM = 2       # 装备制造契约（实测校准）
EQUIP_BUILD_MULTI_MAX = 10    # 单次批量制造上限（与 FAIRY_BUILD_MULTI_MAX 同口径）

# 5038（StcEquip）列 6-19 = 装备可 roll 属性的 "min,max" 原始区间。
# 列序与 _table_meta.json 的 columns 一致（pow/hit/.../bullet_number_up）。
EQUIP_ROLL_COLUMNS = (
    ("pow", 6), ("hit", 7), ("dodge", 8), ("speed", 9), ("rate", 10),
    ("critical_harm_rate", 11), ("critical_percent", 12),
    ("armor_piercing", 13), ("armor", 14), ("shield", 15),
    ("damage_amplify", 16), ("damage_reduction", 17),
    ("night_view_percent", 18), ("bullet_number_up", 19),
)


def _equip_5038_row(equip_id):
    """5038 中该 equip_id 的行（缺表/缺行 → None）。"""
    for r in _stc_rows("5038"):
        try:
            if str(r[0]) == str(equip_id):
                return r
        except IndexError:
            continue
    return None


def _equip_roll_spec(equip_id):
    """5038 列 6-19 的 roll 区间 → {属性: (min,max)}。

    只收**非空**单元格：506 行里 shield/damage_amplify/damage_reduction
    恒为空（该装备没有这条属性），不能重掷。
    """
    row = _equip_5038_row(equip_id)
    out = {}
    if row is None:
        return out
    for attr, col in EQUIP_ROLL_COLUMNS:
        try:
            text = str(row[col] or "").strip()
        except IndexError:
            continue
        if not text:
            continue
        parts = text.split(",")
        if len(parts) < 2:
            continue
        try:
            lo, hi = int(float(parts[0])), int(float(parts[1]))
        except ValueError:
            continue
        if hi < lo:
            lo, hi = hi, lo
        out[attr] = (lo, hi)
    return out


def _equip_initial_raw(lo, hi):
    """按 5038 的 min,max 初始化 raw roll（0..EQUIP_ADJUST_RAW_MAX 口径）。

    客户端用 CalculatePropertyValueByBase(raw, propId) 把 0..10000 的 raw
    映射到 [min,max] 的实际属性值（L1 里 raw 实测有 2387/10000 这类值，
    不可能是 min,max 本身）。这里先按区间滚一个实际值，再反算成 raw：
      · min == max（如 speed "-3,-3"）→ raw 0（显示恒为 min）；
      · 其余 → raw = round((v-min)*10000/(max-min))，v ∈ [min,max]。
    """
    if hi <= lo:
        return 0
    actual = random.randint(lo, hi)
    return int(round((actual - lo) * EQUIP_ADJUST_RAW_MAX
                     / float(hi - lo)))


def _equip_row_rank(row):
    """5038 行 → 星级（col3）；解析失败返回 0。"""
    try:
        return int(row[3])
    except (IndexError, TypeError, ValueError):
        return 0


def roll_equip_id(input_level=0, build_heavy=0, costs=None):
    """装备制造出货：只从 5038（StcEquip）滚。

    第二轮优先用 5068 的 preview/produce_preview 池（资源四元组完全命中
    dt=3/4 行时）；未命中回退旧口径：
    旧实现查 5017.json —— 5017 的样本行是 `4001 白色boss普攻2` 一类技能/
    效果数据，不是装备表；一旦 5017 落盘会滚出错误 id（ask G10 的实质 bug）。
    旧池口径：obtain_ids（列 51）含 "3" 的制造行 + rank（列 3）区间；
    普通 2..5★ / 重型 3..5★ / 特殊 3..5★（input_level≥20 时 4★ 权重更高）。
    """
    formula, lv, _special = _formula_of("equip", {"input_level": input_level,
                                                  "build_heavy": build_heavy},
                                       costs)
    # 星级统一走 EQUIP_STAR_TIERS（2026-11-16）。5068 命中时只把它的
    # preview 当**候选池来源**，星级仍由新表决定并收窄该池——否则 5068
    # 自带的星级权重会把新表整体架空（实测 150×4 时 5★ 出到 33%，断言
    # 要求 5%-12%）。
    _cmp, _ammo, _mre, _part, etotal = _cost_quad(costs)
    rank = _wheel(_tier_weights(EQUIP_STAR_TIERS, etotal))
    stc_row = formula.get("stc_5068")
    if stc_row is not None:
        weights = _formula_5068_equip_pool(stc_row)
        by_id = {}
        for r in _stc_rows("5038"):
            try:
                by_id[int(r[0])] = r
            except (IndexError, TypeError, ValueError):
                continue
        pool = [(by_id[i], w) for i, w in weights.items()
                if i in by_id and _equip_row_rank(by_id[i]) == rank]
        if pool:
            pick = random.choices([r for r, _w in pool],
                                  weights=[w for _r, w in pool], k=1)[0]
            print("[develop] formula=5068:%s lv=%s heavy=%s total=%s -> "
                  "equip=%s rank=%s category=%s dur=%s"
                  % (stc_row.get("id"), lv, build_heavy, etotal, pick[0],
                     pick[3], pick[4], _develop_duration("equip", pick[0])),
                  flush=True)
            return int(pick[0])
        print("[develop] 5068 row=%s 在 rank=%s 下 preview 无有效 5038 id -> "
              "回退 5038 obtain=3 池" % (stc_row.get("id"), rank), flush=True)
    rows = [r for r in _stc_rows("5038")
            if str(3) in _obtain_flags(r, 51)]
    if not rows:
        rows = [r for r in _stc_rows("5038") if int(r[0]) > 0]
    # 星级已在上方按 EQUIP_STAR_TIERS 定好（重型/特殊与普通同用这张表：
    # 制造池 65 行里 5★ 有 25 件，远多于 5 件门槛，不会抽空）。
    pool = []
    for r in rows:
        try:
            if int(r[3]) != rank:
                continue
            if int(r[4]) not in (1, 2, 3):
                continue
            pool.append(r)
        except (IndexError, TypeError, ValueError):
            continue
    if not pool:
        # 空池兜底：该星在池里没有行 → 退到全池任意星级（打日志）
        print("[develop] 装备空池兜底：rank=%s 在 obtain=3 池(%d 行) 里无行 "
              "-> 退到全池" % (rank, len(rows)), flush=True)
        pool = [r for r in rows if int(r[3]) in (2, 3, 4, 5)]
    if not pool:
        pool = rows
    if not pool:
        return 0
    pick = random.choice(pool)
    print("[develop] formula=%s lv=%s heavy=%s total=%s -> equip=%s rank=%s "
          "category=%s dur=%s" % (formula["id"], lv, build_heavy, etotal,
                                  pick[0], pick[3], pick[4],
                                  _develop_duration("equip", pick[0])),
          flush=True)
    return int(pick[0])


def _new_equip_row(d, equip_id):
    """新装备行：schema 照抄 equip_with_user_info 样本（id 键 = 6 千万段自增）。

    键集与官方样本行（23 键）对齐：早先只写 17 键，缺 damage_amplify /
    damage_reduction / night_view_percent / bullet_number_up / adjust_count /
    last_adjust —— 后两个是装备校准（Equip/adjust）要读写的字段，缺失会让
    校准落账无处可写（批次2-7 deviation 点名）。空值取 L1 实测口径：
    属性 "0"、adjust_count "0"、last_adjust ""（325 个未校准行里 314 行是 ""）。

    G1：属性初值不再全 0，而是按 5038 列 6-19 的 min,max 各滚一个 raw
    （见 _equip_initial_raw）。这样新装备的可校准属性集合与数值都和静态表
    一致，客户端打开校准面板能读到合法区间。
    """
    row = {"id": "", "user_id": state.ui(d).get("id"),
           "gun_with_user_id": "0", "equip_id": str(equip_id),
           "equip_exp": "0", "equip_level": "0",
           "pow": "0", "hit": "0", "dodge": "0", "speed": "0", "rate": "0",
           "critical_harm_rate": "0", "critical_percent": "0",
           "armor_piercing": "0", "armor": "0", "shield": "0",
           "damage_amplify": "0", "damage_reduction": "0",
           "night_view_percent": "0", "bullet_number_up": "0",
           "adjust_count": "0", "last_adjust": "",
           "is_locked": "0"}
    for attr, bounds in _equip_roll_spec(equip_id).items():
        row[attr] = str(_equip_initial_raw(bounds[0], bounds[1]))
    eqs = d.setdefault("equip_with_user_info", {})
    if not isinstance(eqs, dict):
        eqs = d["equip_with_user_info"] = {}
    best = 60000000
    for k in eqs:
        try:
            best = max(best, int(k))
        except (TypeError, ValueError):
            pass
    row["id"] = str(best + 1)
    eqs[row["id"]] = row
    return row


@handler("Equip/produceRecover")
def equip_produce_recover(uid, req):
    """装备生产回收（实抓无参查询，进装备制造屏时打）。本地移植口径：无待回收
    产物，回空表（客户端按空列表跳过）。"""
    d = state.load()
    return {"equip_with_user_recover_list": [], "fairy_with_user_recover_list": [],
            "recover_list": [], "list": [],
            "equip_with_user": d.get("equip_with_user_info", {}),
            "user_info": state.ui(d)}


@handler("Equip/StartEquipDevelop")
@handler("Equip/develop")                 # 实抓名（工厂装备制造，2026-10-02）
@handler("Equip/startDevelop")
def start_equip_develop(uid, req):
    """装备制造（同 Gun/developGun 的流程，产物=装备）。扣四资源 + 装备制造契约，
    写 develop_equip_act_info（dict 键=slot），暂存 _equip_build_pending。
    记账守卫：mp/ammo/mre/part 为负或余额不足 → 整单拒绝，响应 equip_id=0。"""
    slot = str(_arg_int(req.get("build_slot"), 1) or 1)
    mp = _arg_int(req.get("mp"), 0)
    ammo = _arg_int(req.get("ammo"), 0)
    mre = _arg_int(req.get("mre"), 0)
    part = _arg_int(req.get("part"), 0)
    heavy = _arg_int(req.get("build_heavy"), 0)
    if None in (mp, ammo, mre, part, heavy) or min(mp, ammo, mre, part) < 0:
        state.log_note("Equip/StartEquipDevelop 非法请求，整单拒绝 mp=%r "
                       "ammo=%r mre=%r part=%r heavy=%r"
                       % (req.get("mp"), req.get("ammo"), req.get("mre"),
                          req.get("part"), req.get("build_heavy")))
        d = state.load()
        resp = _equip_result(d)
        resp.update({"equip_id": 0, "fairy_id": 0, "type": 0,
                     "passive_skill": 0, "quality_lv": 0})
        return resp
    lv = _formula_input_level(req)

    def apply(d):
        ok, why = _wallet_payable(d, {"mp": mp, "ammo": ammo,
                                      "mre": mre, "part": part})
        if not ok:
            return {"why": why, "equip_id": 0}
        # 装备制造契约 item 2 × 1：不足整单拒绝（旧实现直接扣成负数）
        cok, cwhy = _contract_payable(d, EQUIP_CONTRACT_ITEM, 1)
        if not cok:
            return {"why": cwhy, "equip_id": 0}
        equip_id = roll_equip_id(input_level=lv, build_heavy=heavy,
                                 costs={"mp": mp, "ammo": ammo,
                                        "mre": mre, "part": part})
        state.add_wallet(d, mp=-mp, ammo=-ammo, mre=-mre, part=-part)
        u = state.ui(d)
        state.add_item(d, EQUIP_CONTRACT_ITEM, -1)
        acts = _equip_acts(d)
        acts[slot] = {"equip_id": str(equip_id), "build_slot": int(slot),
                      "user_id": u.get("id"), "start_time": state.now(),
                      "mp": str(mp), "ammo": str(ammo), "mre": str(mre),
                      "part": str(part), "input_level": lv, "core": 0,
                      "item_num": 0, "is_produce": 1}
        d.setdefault("_equip_build_pending", {})[slot] = str(equip_id)
        _sync_outhouse_build(d, "102")
        # 任务进度（quest_progress 账本）：装备单件制造记 develop_equip +
        # develop_all。重型口径按**装备面板 type 原值**（普通=1、重型=3，
        # 与 Equip/developMulti 的 docstring / 0x27dc054 一致）——实抓
        # Equip/develop 请求体里没有 build_heavy（→0），旧实现用
        # `if heavy:` 会把普通面板的 1 误记成重型制造。
        _quest_tick(d, "develop_equip", "develop_all")
        if heavy >= 3:
            _quest_tick(d, "special_develop_equip")
        return {"why": "", "equip_id": equip_id}

    res = state.mutate(apply, "Equip/StartEquipDevelop slot=%s mp=%d ammo=%d mre=%d part=%d"
                             % (slot, mp, ammo, mre, part))
    if not isinstance(res, dict):
        res = {"why": "err", "equip_id": 0}
    equip_id = int(res.get("equip_id") or 0)
    if res.get("why"):
        state.log_note("Equip/StartEquipDevelop 未落账 slot=%s mp=%d ammo=%d "
                       "mre=%d part=%d 原因=%s"
                       % (slot, mp, ammo, mre, part, res["why"]))
    else:
        state.log_note("Equip/StartEquipDevelop -> equip=%s" % equip_id)
    d = state.load()
    # 响应键（反汇编 RequestStartEquipmentDevelop::SuccessJsonHandleData）：
    # equip_id 是客户端唯一读的产物 id（其余为妖精/特殊订单口径，给 0）。
    resp = _equip_result(d)
    resp.update({"equip_id": equip_id, "fairy_id": 0, "type": 0,
                 "passive_skill": 0, "quality_lv": 0})
    return resp


def _equip_rescue(d, slot, note, login=False):
    """失步自愈（2026-11-15 实机复现 + 反汇编 78521 定案）：客户端指名
    slot 立即完成/领取而服务端 pending/act 均无记录 = 服务端状态丢失而
    客户端槽位仍在建造（客户端本地 act 来自 develop 响应，只有领取响应
    能让它清卡）。

    DevelopEquipmentController::RequestFinishDevelopEquipHandle（meta
    78521）对「无产物」没有任何安全形状：equip_with_user 缺键/null →
    Equip::.ctor(null) NullReferenceException（get_Item 缺键回 null，
    见 JsonData::get_Item meta 37401 TryGetValue 语义）；空 dict/全表 →
    ctor get_Item('equip_id') 回 null → 同样 NRE；假行/妖精分支 = 幽灵
    入包。故唯一干净的修法是服务端 Roll 一件合法装备复活 act+pending，
    让随后的领取走正常链路（入包+响应带行+卡片清空，无再点入口）。

    限流 120s/slot（_equip_rescue_ts 落盘）：响应回来前的连点/重试最多
    多一次静默 NRE，绝不重复入包。

    2026-11-19 收紧：**只允许登录结算路径调用**（login=True）。请求路径
    （Equip/finishDevelop / Equip/quickDevelop）传默认 login=False 一律
    拒绝——旧实现在任意 build_slot 上每 120s 白 roll 一件装备且不扣资源/
    契约，是无限刷装备漏洞。登录对账（settle_develop_reconcile）**不调用**
    本函数：它只把 act 行里已有的 equip_id 补进 pending，不凭空 roll 新
    装备（否则重登本身就成了出货口）。返回 True=已复活。"""
    if not login:
        state.log_note("Equip rescue 拒绝：非登录结算路径 slot=%s（%s）"
                       % (slot, note))
        return False
    now = state.now()
    resc = d.get("_equip_rescue_ts")
    if not isinstance(resc, dict):
        resc = d["_equip_rescue_ts"] = {}
    try:
        last = int(resc.get(str(slot)) or 0)
    except (TypeError, ValueError):
        last = 0
    if now - last < 120:
        return False
    equip_id = roll_equip_id()
    u = state.ui(d)
    acts = _equip_acts(d)
    acts[str(slot)] = {"equip_id": str(equip_id), "build_slot": int(slot),
                       "user_id": u.get("id"),
                       "start_time": now - 86400 * 30,
                       "mp": "10", "ammo": "10", "mre": "10", "part": "10",
                       "input_level": 0, "core": 0, "item_num": 0,
                       "is_produce": 1}
    pending = d.get("_equip_build_pending")
    if not isinstance(pending, dict):
        pending = d["_equip_build_pending"] = {}
    pending[str(slot)] = str(equip_id)
    resc[str(slot)] = now
    state.log_note("Equip 自愈复活 slot=%s equip=%s（服务端无记录：%s）"
                   % (slot, equip_id, note))
    print("[equip] rescue slot=%s equip=%s (%s)" % (slot, equip_id, note),
          flush=True)
    return True


def _collect_equip(d, slot, quick):
    """领取该槽装备 → 新行 + 移除 act/pending。

    领取闸门见 _collect_gate：已完成（start_time + 5038 列 33 建造时长
    <= now）直接领，**不扣**快速契约；未完成时只有 quick 为真且契约够才领
    （付费跳倒计时）。不满足 → 返回 (None, 0)，不发放、不清 act/pending。
    quick 只在**有产物且确实是快速领取**时扣 item 3，且**必须扣满**
    （_pay_quick_item 回 ok=False → 不发放、不清 act/pending）。
    返回 (row, 实扣 item3)。

    2026-11-19：请求路径**不再**走 _equip_rescue。旧实现在「pending/act
    均无记录」时立刻 roll 一件装备复活，任意 build_slot 每 120s 白拿一件
    （不扣资源、不扣契约）= 无限刷装备漏洞。自愈已收归登录结算
    （settle_develop_reconcile 补 pending；见 _equip_rescue 注释），请求
    路径查不到产物就回空（78521 的 NRE 由客户端本地 act 已被登录对账
    清掉来规避）。"""
    allowed, pay_quick = _collect_gate(d, "equip", slot, quick, 1)
    if not allowed:
        return None, 0
    pending = d.get("_equip_build_pending") or {}
    try:
        equip_id = int(pending.get(str(slot), 0) or 0)
    except (TypeError, ValueError):
        equip_id = 0
    acts = _equip_acts(d)
    act = acts.get(str(slot))
    if not equip_id and isinstance(act, dict):
        try:
            equip_id = int(act.get("equip_id") or 0)   # 老 act 行也能领
        except (TypeError, ValueError):
            equip_id = 0
    if not equip_id:
        return None, 0
    paid = 0
    if pay_quick:
        paid, ok = _pay_quick_item(d, 1)
        if not ok:
            # 契约不足：不发放、不清 act/pending（只补不清）
            return None, 0
    pending.pop(str(slot), None)
    row = _new_equip_row(d, equip_id)
    acts.pop(str(slot), None)
    # 装备制造室（102）建造列与 act 条数同步（口径同登录对账）
    _sync_outhouse_build(d, "102")
    return row, paid


_EU_FULL = object()   # equip_with_user 键取全表（94922 全领族口径）


def _equip_result(d, add_list=None, cost_item3=0, eu_row=_EU_FULL):
    """装备制造类端点统一响应（键名来自反汇编
    RequestGetAllDevelopEquipment::SuccessJsonHandleData）：
    equip_with_user_add_list（本次新增行）/ fairy_with_user_add_list /
    cost_item3_num（扣快速制造契约数）/ equip_with_user（全表，客户端重建用）。

    eu_row 三态（2026-11-15 反汇编 DevelopEquipmentController::
    RequestFinishDevelopEquipHandle meta 78521 钉死）：
      · _EU_FULL（默认）→ equip_with_user = 全表 dict（finishAllDevelop /
        produceRecover 旧口径，不动）。
      · dict → equip_with_user = **单行装备 dict**。78521 把该键的值直接喂给
        Equip::.ctor(JsonData)（逐键 get_Item：equip_id/id/is_locked/
        gun_with_user_id/pow/hit/dodge/speed/rate/critical_percent/
        critical_harm_rate/armor_piercing/armor/shield/damage_amplify/
        damage_reduction/night_view_percent/bullet_number_up/equip_level/
        equip_exp/adjust_count，缺键即抛）→ 加背包 → PlayGetEquipAnim →
        UpdateSlots。旧的全表 dict 让 ctor 读 ['equip_id'] 失败，异常中断
        handler，卡片停在「制造完毕」——这就是单件领取不清空的根因。
      · None → **省略 equip_with_user 键**。2026-11-15 实机定案：78521 对
        「无产物」没有安全形状（缺键 → Equip::.ctor(null) NRE，卡片卡
        「制造完毕」、连点静默 NRE）。2026-11-19 起无产物**不再** roll 新
        装备（_equip_rescue 收归登录结算，请求路径不许复活），改为省略键 +
        空 add_list：客户端「没有可领取」正常返回，绝不入包幽灵装备。
    可选键 fairy_with_user 在 78521 里走 Contains 分叉且 get_Long（数字），
    装备领取一律不带。"""
    eqs = d.get("equip_with_user_info", {})
    resp = {"equip_with_user_add_list": add_list or [],
            "fairy_with_user_add_list": [],
            "cost_item3_num": cost_item3,
            "equip_with_user_info": eqs,
            # 客户端按 dict（键=槽）读制造行；官方存档的 list 形态在这里
            # 统一成 dict（_equip_acts 只搬不删；空 list → {}）
            "develop_equip_act_info": _equip_acts(d),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}
    if eu_row is _EU_FULL:
        resp["equip_with_user"] = eqs          # 全领族：全表 dict
    elif eu_row is not None:
        resp["equip_with_user"] = eu_row       # 78521：单行 dict
    # eu_row=None：省略键（回 null 值会被 Equip::.ctor 的 null 分支吃到）
    return resp


@handler("Equip/FinishDevelopEquip")
@handler("Equip/finishDevelop")           # 命名对齐（未实抓待验）
def finish_develop_equip(uid, req):
    """装备制造单个领取。请求 {build_slot, if_quick}（G9：if_quick 时才扣
    快速制造契约；无产物不扣）。"""
    slot = str(int(req.get("build_slot") or 1))
    try:
        quick = bool(int(req.get("if_quick") or 0))
    except (TypeError, ValueError):
        quick = False

    def apply(d):
        return _collect_equip(d, slot, quick)

    row, paid = state.mutate(
        apply, "Equip/finishDevelop slot=%s quick=%s" % (slot, quick))
    d = state.load()
    # meta 78521：equip_with_user 必须是单行 dict（Equip::.ctor 逐键 get_Item）；
    # 无产物时省略该键（见 _equip_result eu_row 注释）。
    return _equip_result(d, [row] if row else [], cost_item3=paid,
                         eu_row=row if row else None)


@handler("Equip/QuickEquipDevelop")
@handler("Equip/quickDevelop")            # 实抓名
def quick_equip_develop(uid, req):
    """装备制造立即完成（meta 78519 协议，2026-11-15 反汇编+实机钉死）。

    客户端 DevelopEquipmentController::RequestQuickDevelopEquipHandle
    （meta 78519，VA 0x24ebb38）= WWW::get_text → ConnectionController::
    CheckONE → 本地清槽计时（str wzr,[x21,#0x24]）→ 本地
    set_quickDevelop(quick-1)（普通槽 w22=1；槽类型==3 时扣表值
    game_config_info.special_equip_quickinput=10，重型 LOCKED 暂不可达）→
    **无条件** bl RequestFinishDevelopEquip（0x024ebd48）。

    CheckONE（meta 59315）= text=='1' || AuthCode.Decode(text)=='[]'，
    **只认明文 ack**：回加密全量对象必弹「程序运行错误！请重新登录!」
    （19:35 版两轮实机 + logcat 8047 行 ProcessExceptionReport ← CheckONE ←
    RequestQuickDevelopEquipHandle 实证），且 CheckONE 失败路径不发
    finishDevelop。响应文本在 CheckONE 之后不再被读，明文 [] 即可。

    因此本端点职责 = 扣 item3×1（与客户端本地扣减对齐；78520 的
    finishDevelop 请求体只有 build_slot、无 if_quick，不会二次扣）+
    结束计时（act 行 start_time 拉到 30 天前，重登显示「建造完毕」）+
    回明文 []。**产物不在这里领**：保留 pending/act，供客户端紧随的
    Equip/finishDevelop 走 _collect_equip 出产物 + 78521 全量响应
    （equip_with_user=单行 dict）——「直接出产物+回全量」口径由领取响应承担。

    旧「等自愈」病根的修法：**改为登录结算对账**（settle_develop_reconcile
    把 act 行的 equip_id 补进 _equip_build_pending）。请求路径**不再**调用
    _equip_rescue：任意 build_slot 每 120s 白 roll 一件装备（不扣资源、不扣
    契约）就是无限刷装备漏洞。服务端查不到该槽就回 0（不扣费、不结束计时），
    客户端本地扣的 1 由重登以服务端 L1 为准回补。"""
    slot = str(int(req.get("build_slot") or 1))

    def apply(d):
        pending = d.get("_equip_build_pending")
        acts = _equip_acts(d)
        has = ((isinstance(pending, dict) and str(slot) in pending)
               or str(slot) in acts)
        if not has:
            return 0
        paid, ok = _pay_quick_item(d, 1)
        if not ok:
            # 契约不足：不结束计时（act 行 start_time 保持原值），槽位留着
            # 继续倒计时。
            return 0
        if str(slot) in acts:
            acts[str(slot)]["start_time"] = state.now() - 86400 * 30
        return paid

    paid = state.mutate(apply, "Equip/quickDevelop slot=%s" % slot)
    state.log_note("Equip/quickDevelop slot=%s paid_item3=%s（明文 ack，产物留 finishDevelop）"
                   % (slot, paid))
    _ensure_plain_ack("Equip/quickDevelop")
    return []


@handler("Equip/FinishAllDevelopEquip")
@handler("Equip/finishAllDevelop")        # 实抓名（工厂"领取全部"，2026-10-02）
def finish_all_develop_equip(uid, req):
    """装备制造领取全部（{is_cost_item3/if_quick}）；cost_item3_num 回实扣数。

    只领「已完成」的槽（start_time + _develop_duration("equip", equip_id)
    <= now，见 _develop_collectible）。导入的官方存档只带 develop_equip_act_info
    而没有 _equip_build_pending，旧实现把还在倒计时的 act 行也直接出货。
    未完成的槽：请求 is_cost_item3/if_quick 为真且快速契约足够时才领（付费
    跳倒计时），否则**跳过**（不领、不清 act/pending），倒计时结束再来领。
    """
    try:
        quick = bool(int(req.get("is_cost_item3") or req.get("if_quick") or 0))
    except (TypeError, ValueError):
        quick = False

    def apply(d):
        slots = set((d.get("_equip_build_pending") or {}).keys())
        slots |= set(_equip_acts(d).keys())
        pairs = []
        paid_total = 0
        skipped = 0

        def _slot_order(v):
            # 数值排序（字符串序会把 "10" 排在 "2" 前）；读不出数字的脏键
            # 垫底 (1, 0)——仍会走领取闸门（闸门自己拒），只是排最后。
            try:
                return (0, int(v))
            except (TypeError, ValueError):
                return (1, 0)

        for s in sorted(slots, key=_slot_order):
            # 领取闸门在 _collect_equip 内部（_collect_gate）
            r, paid = _collect_equip(d, s, quick)
            paid_total += paid
            if r:
                pairs.append((s, r))
            else:
                skipped += 1
        if skipped:
            state.log_note("Equip/finishAllDevelop 跳过未完成槽 %d 个" % skipped)
        return pairs, paid_total

    pairs, paid_total = state.mutate(
        apply, "Equip/finishAllDevelop quick=%s" % quick)
    state.log_note("Equip/finishAllDevelop quick=%s -> n=%s paid_item3=%s"
                   % (quick, len(pairs or []), paid_total))
    d = state.load()
    # meta 94925（RequestGetAllDevelopEquipment::SuccessJsonHandleData）：
    #   e = equip_with_user_add_list[i]
    #   if (e.Contains("equip_with_user")) {                // 0x2e8ac5c
    #     Equip::.ctor(e.get_Item("equip_with_user"), 1, 0) // 0x2e8ac7c/0x2e8aca8
    #   } else if (!e.Contains("equip_id")) continue;       // 0x2e8ad48 第二分支
    #   else { eid = e["equip_id"].get_Int();               //   0x2e8ad9c
    #          slot = e["build_slot"].get_Int();            //   0x2e8adec
    #          <List<DevelopAction> 0x3d0>.Find(谓词) → Remove }   // 0x596a21c/0x596b5b0
    # 两条分支互斥：第一分支（含 equip_with_user）进包后**不**走第二分支；
    # 裸装备行落进第二分支，连 equip_id 都没有才被 continue 掉。（旧伪代码
    # 把 continue 写进第一分支、下面又接 else if，continue 与 else-if 互斥
    # ——已按 R4 复核结论订正为上面的 if/else-if 结构。）而 cost_item3_num
    # 的扣减（set_quickDevelop(quick - cost_item3_num)，0x2e8ac00）在循环
    # **之前**无条件执行。所以元素必须包一层 equip_with_user，否则「领取
    # 全部 + 使用快速制造契约」= 契约扣了、装备一件不进包（用户 2026-11-20
    # 实测现象）。第二分支同样必填：只带 equip_with_user 时装备能进包，但
    # Find+Remove 不执行 → 制造卡片永远留在列表里（2026-11-20 独立复核 R4）。
    # equip_id 走 get_Int，裸行里是 str，这里转 int（数字串 Int32::Parse 可过）；
    # build_slot 用收集时的槽号（_new_equip_row 23 键里没有这个字段）。
    # 人形/妖精的领取全部**不用**包：94916 无 Contains（直读 gun_id），
    # 95214 查的是 fairy_id / fairy_with_user_id（裸行字段）。
    #
    # **每件装备发两个元素**（2026-11-21 R6 定案）：上面两条分支互斥，
    # 所以单个元素无论怎么拼都只能命中一条——
    #   · 只带 equip_with_user → 入包，但 Find+Remove 不执行，卡片留着；
    #   · 只带 equip_id/build_slot → 清卡片，但装备不进包。
    # 发两个元素后，两种契约解释下都成立：
    #   · 互斥（if/else-if）：元素1 入包、查 equip_id 时缺键即止；
    #                        元素2 缺 equip_with_user → 落第二分支清卡片。
    #   · fallthrough（if 后无 else）：元素1 入包后查 equip_id 缺失即止；
    #                        元素2 跳过入包 → 清卡片。
    # 两个元素都是非空 dict，不会命中「元素为 null」的 null 检查。
    wrapped = []
    for s, r in (pairs or []):
        if not isinstance(r, dict):
            continue
        try:
            eid = int(r.get("equip_id") or 0)
        except (TypeError, ValueError):
            eid = 0
        try:
            slot = int(s)
        except (TypeError, ValueError):
            # 槽号读不出数字：只发入包元素，不写 build_slot=0——94925
            # 会拿 0 建 DevelopAction（slot=0 找不到对应房间的制造卡片，
            # Find+Remove 也永远对不上 → 客户端留幽灵卡）。行已落服务端
            # 存档（下次全量同步可见），只是本单响应不带清理元素。
            wrapped.append({"equip_with_user": r})
            continue
        wrapped.append({"equip_with_user": r})
        wrapped.append({"equip_id": eid, "build_slot": slot})
    return _equip_result(d, wrapped, cost_item3=paid_total)


@handler("Equip/developMulti")
def equip_develop_multi(uid, req):
    """装备批量制造（RequestBatchDevelopEquipment 同族）。

    请求器 = RequestBatchDevelopEquipment（meta 94921，`lit_slot.py --scan
    94921` 复核键序）：`mp, ammo, mre, part, input_level, build_quick,
    build_multi, build_heavy`（无 build_slot，start 恒兜底 1；旧链实抓
    logcat 12614 `{"build_slot":5,"build_multi":2,"mp":100,...}` 才带）。
    mp/ammo/mre/part 是**单件**成本：客户端 SuccessJsonHandleData（meta
    94922）按 developNum 相乘后本地扣款（0x27dc8e8 起 `msub w1, w24, w23,
    w21` → set_mp，其余三项同款；quick/非 quick 两分支循环退出后都落到
    0x27dc848 同一段扣款），请求体不乘。

    build_heavy 是**布尔**，不是 type 原值（2026-11-20 逐指令复核 94921
    `Request` @0x27dbe14）：
        w8 = [x19+0x4c]                ; = 面板 type
        if (w8 == 3)      Write(1)     ; 重型
        else if (w8 == 1) Write(0)     ; 普通
        else              /* 不写该键 */
    即 0=普通、1=重型、缺键=其它 type（妖精/精密/人形 0、2）。实抓的
    Equip/developMulti 全是 `build_heavy:0`（type=1 普通装备批量）。
    旧注释把 0/1 误当成 type 原值 1/3，于是 `heavy == 3` 永不成立：
    重型批量的任务进度不加、快速契约 qi 永远按 1 扣（客户端按
    special_equip_quickinput 扣）。

    优先从 build_slot 起连续选槽，空槽不足时按可用槽数制造。装备与妖精**共用
    同一批制造栏位**（同 max_equip_build_slot 空间）：占用集合并上妖精侧
    `_fairy_build_pending` + `develop_fairy_act_info` 行，防两边互相把
    同一槽写重（act 行 schema 同单件 Equip/develop：dict 键=slot）。
    四资源按 costs×实造数扣（先 _wallet_payable 校验，余额不足整单拒绝，
    不扣成负数）、装备制造契约 item 2 按实造数扣；逐槽写 develop_equip_act_info
    与 _equip_build_pending（act 行存**每件**成本，与单件口径一致）。

    批量数来源链（r47）：实抓请求只有 {"mp":10,"build_multi":2,...}
    （logcat 145010 崩溃前实抓），旧链 developNum/develop_num/num 全空 →
    批量恒 1；补 build_multi（与 Fairy/develop 同族键）。上限
    EQUIP_BUILD_MULTI_MAX（10，与 FAIRY_BUILD_MULTI_MAX 同口径），超限
    整单拒绝、不扣资源不写行。

    响应（meta 94922 RequestBatchDevelopEquipment::SuccessJsonHandleData
    反汇编契约，r47 修复 + 本轮补快速分支）：按请求 build_quick 双分支——
    · 非快速（[0x44]!=1，0x27dc0a0）：**dict 根**，'equip_ids' 必须是
      **长度 ≥ developNum 的数组**且每元素为 dict{slot, info{equip_id,
      fairy_id, type, passive_skill, quality_lv}}（循环1 上界=客户端请求
      数，逐元素 get_Item(Int32) 后读 ['slot']/['info'] 五键；回 int id
      数组 → get_Item(Int32) 抛 ArgumentOutOfRangeException，18:45:15
      logcat 145010/145022 实证崩溃）。失败也要填满 N 个合法元素
      （equip_id=0，循环1 只 get_Int 不查表）。
    · 快速（[0x44]==1，0x27dc428 起）：客户端先本地
      set_quickDevelop(quick - developNum*qi)（qi = type==3 时
      Data::GetInt('special_develop_quickInput')，否则 1），再按**数组根**
      get_Count 循环（0x27dc4e8 int 下标 / 0x27dc810），元素
      Contains('equip_with_user') 时把该键值喂给 Equip::.ctor(行, 1, 0)
      直接入包（键集=78521 定案 23 键，_new_equip_row 对齐）。故快速分支
      服务端立即落行、清 pending/act、扣 item 3×实造数，响应回
      **数组** [{"equip_with_user": <新行>}]；元素缺该键时 Contains 为假
      直接跳过（0x27dc504/0x27dc604）→ 失败兜底给空 dict {}（元素本身为
      null 会命中 0x27dc4f0→0x27dc5d4 的 null 检查抛异常，绝不能回 null）。
    根级另保留 _equip_result 全表键（94922 非快速分支不读，无害）+
    equip_with_user_add_list = 本次新增的制造中 act 行（r47 C：恒 [] 无反馈；
    该键 94922 不读——keyscan 12 键无 add_list，仅满足非空口径）。
    """
    try:
        num = int(req.get("developNum") or req.get("develop_num")
                  or req.get("num") or req.get("build_multi") or 1)
    except (TypeError, ValueError):
        num = 1
    num = max(1, num)
    try:
        start = int(req.get("build_slot") or 1)
    except (TypeError, ValueError):
        start = 1
    per = _multi_costs(req)
    lv = _formula_input_level(req)
    heavy = int(req.get("build_heavy") or 0)
    try:
        quick = bool(int(req.get("build_quick") or 0))
    except (TypeError, ValueError):
        quick = False

    def apply(d):
        if num > EQUIP_BUILD_MULTI_MAX:
            return {"why": "multi-range:%d>%d"
                           % (num, EQUIP_BUILD_MULTI_MAX), "ids": [],
                    "slots": [], "qrows": []}
        try:
            max_slot = int(state.ui(d).get("max_equip_build_slot") or 0)
        except (TypeError, ValueError):
            max_slot = 0
        # 装备与妖精共用同一批制造栏位：占用集合并上妖精侧 pending（dict
        # 键=slot）与 develop_fairy_act_info 行（list，每行 build_slot）。
        occupied = set((d.get("_equip_build_pending") or {}).keys())
        occupied |= set((d.get("_fairy_build_pending") or {}).keys())
        acts = _equip_acts(d)
        occupied |= set(acts.keys())
        for a in d.get("develop_fairy_act_info") or []:
            if isinstance(a, dict):
                occupied.add(str(a.get("build_slot") or ""))
        # card_slots=True：客户端每个装备槽位有普通/重型两张卡（slotId
        # = 2n-1 / 2n），批量只能分配奇数，否则产物显示到「装备重型制造」
        # 卡上（2026-11-21 用户报的现象）。详见 _multi_slots 的 docstring。
        slots = _multi_slots(d, start, num, max_slot, occupied, partial=True,
                             card_slots=True)
        if slots is None:
            return {"why": "slot-range", "ids": [], "slots": [], "qrows": []}
        # 客户端 94922 按 build_multi 本地扣费且按请求数读回包。
        # 缺槽时尽量出货并补齐回包，服务端扣费、契约和任务只算实造件数。
        made = len(slots)
        total = {k: v * made for k, v in per.items()}
        ok, why = _wallet_payable(d, total)
        if not ok:
            return {"why": why, "ids": [], "slots": slots, "qrows": []}
        # 装备制造契约 item 2 × made：不足整单拒绝（旧实现直接扣成负数）
        cok, cwhy = _contract_payable(d, EQUIP_CONTRACT_ITEM, made)
        if not cok:
            return {"why": cwhy, "ids": [], "slots": slots, "qrows": []}
        # 快速分支要扣 item 3 × made 才直接出货：整单先预检，不足不落账。
        if quick and not _develop_quick_ok(d, made):
            return {"why": "no-quick-contract:%d>%d"
                           % (made, _item_num(d, QUICK_DEVELOP_ITEM)),
                    "ids": [], "slots": slots, "qrows": []}
        ids = []
        pending = d.setdefault("_equip_build_pending", {})
        now = state.now()
        for s in slots:
            # 出池按**单件** per（星级门槛吃单件四元组，与 Gun/developMultiGun
            # 逐槽 roll(..., costs=单件) 同口径；整单 total 会把门槛放大 N 倍）。
            eid = roll_equip_id(input_level=lv, build_heavy=heavy,
                                costs=dict(per))
            ids.append(eid)
            pending[str(s)] = str(eid)
            acts[str(s)] = {"equip_id": str(eid), "build_slot": int(s),
                            "user_id": state.ui(d).get("id"),
                            "start_time": now, "mp": str(per["mp"]),
                            "ammo": str(per["ammo"]),
                            "mre": str(per["mre"]),
                            "part": str(per["part"]), "input_level": lv,
                            "core": 0, "item_num": 0, "is_produce": 1}
        state.add_wallet(d, mp=-total["mp"], ammo=-total["ammo"],
                         mre=-total["mre"], part=-total["part"])
        state.add_item(d, EQUIP_CONTRACT_ITEM, -made)
        _sync_outhouse_build(d, "102")
        # 任务进度：装备批量制造（与单件 start_equip_develop 同口径），按
        # 实造件数记；build_heavy 是布尔（见 docstring 94921 Request 逐指令
        # 复核），只有 1 才算重型。
        _quest_tick(d, "develop_equip", "develop_all", n=made)
        if heavy == 1:
            _quest_tick(d, "special_develop_equip", n=made)
        qrows = []
        if quick:
            # 快速分支（94922 isQuick==1）：客户端直接按响应建 Equip 入包，
            # 服务端必须真落行，且行 id 与 equip_with_user_info 一致（下次
            # 全量同步才对得上）。
            for s, eid in zip(slots, ids):
                erow = _new_equip_row(d, eid)
                qrows.append((s, erow))
                pending.pop(str(s), None)
                acts.pop(str(s), None)
            # 契约已在整单预检时确认够扣 made 张（见上方 no-quick-contract 分支）
            paid, _ok = _pay_quick_item(d, made) if qrows else (0, True)
            # 客户端本地 set_quickDevelop(quick - developNum*qi)：qi 在
            # type==3（重型）时取 special_develop_quickInput，否则 1
            # （94922 0x27dc054/0x27dc428）。服务端只在存档里已有该字段时
            # 同步扣（缺字段不凭空造，口径同 Gun/developMultiGun）。
            qi = _game_config_int("special_develop_quickInput", 10) \
                if heavy == 1 else 1
            u = state.ui(d)
            if u.get("quickDevelop") is not None:
                try:
                    cur = int(u.get("quickDevelop") or 0)
                except (TypeError, ValueError):
                    cur = 0
                u["quickDevelop"] = str(max(0, cur - made * qi))
            return {"why": "", "ids": ids, "slots": slots, "qrows": qrows,
                    "paid_item3": paid, "qi": qi, "made_total": total}
        return {"why": "", "ids": ids, "slots": slots, "qrows": [],
                "made_total": total}

    # mutate 备注：note 在 apply 跑之前就得成形，实造 made 那时未知，所以
    # 这里只报**请求口径**（名义 n + 单件 per），不报会撒谎的 nominal total；
    # 实扣 made 口径 total 由 apply 带回（res["made_total"]），落在下方
    # print / log_note。
    res = state.mutate(apply, "Equip/developMulti start=%s n=%s "
                       "costs(单件per)=%s quick=%s heavy=%s"
                       % (start, num, per, quick, heavy))
    if not isinstance(res, dict):
        res = {"why": "err", "ids": [], "slots": [], "qrows": []}
    # 落账口径 total：apply 内按实造 made 重算带回；缺键（未落账路径）时
    # 按实选槽 len(res["slots"]) 函数外重算——不再用名义 num 的 total。
    made_total = res.get("made_total")
    if not isinstance(made_total, dict):
        made_total = {k: v * len(res.get("slots") or [])
                      for k, v in per.items()}
    if res.get("why"):
        state.log_note("Equip/developMulti 未落账 start=%s n=%s 实选槽=%d "
                       "made 口径 costs=%s 原因=%s"
                       % (start, num, len(res.get("slots") or []),
                          made_total, res["why"]))
    print("[develop] Equip/developMulti start=%s n=%s costs=%s ids=%s %s"
          % (start, num, made_total, res.get("ids"), res.get("why")),
          flush=True)
    d = state.load()
    ids = res.get("ids") or []
    slots = res.get("slots") or []
    qrows = res.get("qrows") or []
    if quick:
        # 快速分支响应根 = **数组**（94922 0x27dc4e8 int 下标 + 0x27dc810
        # get_Count 循环）：每元素 {"equip_with_user": <新行 dict>}；
        # 未落账项给空 dict（Contains('equip_with_user') 为假 → 客户端跳过；
        # 元素为 null 会命中 null 检查抛异常，绝不能回 null）。
        # 长度必须 = developNum（短数组只是少入包，仍按满数补齐）。
        qlist = []
        for s, erow in qrows:
            qlist.append({"equip_with_user": erow})
        while len(qlist) < num:
            qlist.append({})
        return qlist
    acts = _equip_acts(d)
    # meta 94922 契约：equip_ids 长度 ≥ 请求数，每元素 dict{slot, info}；
    # info 五键 get_Int 写 DevelopAction（type!=0→客户端存 2，与妖精 0 区分）。
    # 失败（why 非空）也必须填满 num 个合法元素，否则 get_Item(Int32) 越界。
    items = []
    adds = []
    slot_set = set(slots)
    for i in range(num):
        # 实造槽只覆盖前 made 个元素，其余是纯占位（equip_id=0）。占位槽号
        # 不能再用 start+i 兜底：那是请求里的名义起点，会与实造槽/已占用槽
        # 重复（客户端按 slot 建 DevelopAction，重复槽会盖掉真实制造）或落
        # 出 1..cap 越界；占位给 0 —— 不落在任何真实槽位上（94922 循环1
        # 只 get_Int 不查表，0 不会与任何房间对上）。
        s = slots[i] if i < len(slots) else 0
        eid = ids[i] if i < len(ids) else 0
        items.append({"slot": int(s),
                      "info": {"equip_id": int(eid or 0), "fairy_id": 0,
                               "type": 1, "passive_skill": 0,
                               "quality_lv": 1}})
        # add_list 只收本次实造 made 槽新建的 act 行：占位槽不查 acts，
        # 否则 acts.get(str(start+i)) 会捞到别单落在同槽号的旧「制造中」行，
        # 客户端把它当本次新增重复显示。
        arow = acts.get(str(s)) if s in slot_set else None
        if isinstance(arow, dict):
            adds.append(arow)          # 本次新增的「制造中」act 行
    resp = _equip_result(d, add_list=adds)
    resp["equip_ids"] = items
    resp["equip_id"] = ids[-1] if ids else 0
    return resp


@handler("Equip/developCollectList")
def equip_develop_collect_list(uid, req):
    """工厂制造记录列表（FairyBuild / 装备制造页打开时请求）。

    反汇编 `FactoryDevelopLogController::RequestEquipCollectionListHandle`
    (0x3436398)：
      · `json.get_Item("log_list")`（字面量 slot 0x7b3aa60，memfix 解析
        为 'log_list'）后 `get_Count` 遍历；
      · 每条交给 `EquipDevelopLog::.ctor`(0x33acf08) → `DevelopLog::.ctor`
        (0x24ed4cc)，必填键：id/user_id(Long)、dev_uname(String)、
        dev_lv/mp/ammo/mre/part/dev_time(Int)；EquipDevelopLog 另读
        equip_id/fairy_id/dev_type/input_level/core/item_num(Int)。
    未注册时 gfserver 回 `{"gfserver_unhandled": ...}`，客户端
    `get_Item("log_list")` 取到 null → `get_Count` 抛
    `InvalidOperationException: The JsonData instance has to be initialized
    first`（2026-10-19 22:18:21 实机 crashlog 实证，妖精制造页当场崩）。
    L1 没有制造历史表；回合法空数组，客户端 Count=0 不崩、记录页为空。
    """
    return {"log_list": []}


@handler("Gun/developCollectList")
def gun_develop_collect_list(uid, req):
    """工厂制造记录列表（人形制造页 / 制造记录页打开时请求）。

    反汇编 `FactoryDevelopLogController::RequestGunCollectionListHandle`
    (0x34354b4)：
      · `json.get_Item("log_list")`（adrp 0x7b3a000 + ldr #0xa60 →
        字面量 slot 0x7b3aa60，GF_META=memfix 解析为 'log_list'）后
        `get_Count` 遍历；
      · 每条 `get_Item(Int32)` 交给 `GunDevelopLog::.ctor`(0x242586c)，
        与 Equip 版除日志类型外同构。
    未注册时 gfserver 回 `{"gfserver_unhandled": ...}`，客户端
    `get_Item("log_list")` 取到 null → `get_Count` 抛
    `InvalidOperationException: FactoryDevelopLogController 解析未注册
    端点 Gun/developCollectList 兜底响应`（2026-11-16 实机
    requests.log 实证 `Gun/developCollectList [未注册兜底]`）。
    L1 没有制造历史表；回合法空数组，客户端 Count=0 不崩、记录页为空。
    """
    return {"log_list": []}


def _equip_recover_cost(equip_id):
    """装备回收（Equip/coreRecoverEquip）的四资源成本 {mp,ammo,mre,part}。

    表来源：game_config_info `equip_recover_supplies`
    （data/stc/game_config_info.json:855，值
    "200,200,200,200;100,100,100,100;120,120,120,120;140,140,140,140;
    160,160,160,160"）—— 分号分组、组内逗号四值。
    **索引口径未实证**：反汇编 94935 只证明成本取自 RequestRecoverEquip
    实例的 [x0+0x3c/0x40/0x44/0x48]（客户端本地算好），不证明按什么维度
    选组。这里按 5038 的 rank 列（_table_meta.json 的 columns 序：rank=索引
    3）取第 rank 组并夹到 1..len(groups)——组 2..5（100/120/140/160）随
    rank 单调递增，与「越稀有越贵」自洽，属**推断**，实机验证后再定形。
    5038 查不到该 equip_id、或成本表缺失/坏值 → None（调用方拒绝整单）。
    """
    raw = _game_config_str("equip_recover_supplies")
    if not raw:
        return None
    groups = []
    for grp in raw.split(";"):
        vals = []
        for x in grp.split(","):
            try:
                vals.append(int(x.strip() or 0))
            except ValueError:
                vals = []
                break
        if len(vals) >= 4:
            groups.append(vals[:4])
    if not groups:
        return None
    src = _equip_5038_row(equip_id)
    if src is None:
        return None
    try:
        rank = int(src[3] or 0)
    except (IndexError, TypeError, ValueError):
        rank = 0
    idx = min(max(rank, 1), len(groups)) - 1
    mp, ammo, mre, part = groups[idx]
    return {"mp": mp, "ammo": ammo, "mre": mre, "part": part}


@handler("Equip/coreRecoverEquip")
def equip_core_recover_equip(uid, req):
    """装备回收（RequestRecoverEquip.SuccessJsonHandleData midx=109969
    meta=94935，VA 0x281a654，0x324 字节，未加密已完整反汇编）。

    信封：**json**（方法名以 SuccessJsonHandleData 结尾 = '#'+gzip 信封，
    判据见 handlers.py:34593-34594）。证据来源：URL 字面量
    tools/_simrecon_requrls_map.out:260 static+0x828 'Equip/coreRecoverEquip'
    （紧邻 :259 static+0x820 'Gun/coreRecoverGun'，同属回收组）。
    请求键：`equip_id` —— Request meta 94934 / VA 0x281a424，keyscan 在
    0x0281a4cc-0x0281a4dc 实证 WritePropertyName('equip_id')，
    `ldr w21,[x19,#0x38]` 是该请求体唯一 int 值。
    响应键：**响应根本身就是一条装备 dict**（不是包裹对象）。
    0x0281a6ec `JsonData::Contains(响应根, 'id')`：为假 → 0x0281a73c 直接
    ret（不扣资源、不入包）；为真 → 依次 `UserInfo::get_mp/ammo/mre/part`
    减 [x20+0x3c/0x40/0x44/0x48]（0x0281a774/0x281a7d0/0x281a82c/0x281a888
    的 `sub w1,w22,w24` + set_*），再 0x0281a8b8 `Equip::.ctor(响应根,1,0)`
    + 0x0281a918 `Performance::.ctor` 入包。故响应必须回 Equip::.ctor 的
    20 键集（handlers.py:18516-18520 由 meta 78521 反汇编钉死）作**根级**
    单行 dict。

    **与契约 reuse 段的冲突（已在 open 记录）**：reuse 写
    `_equip_result(d, add_list=[row], eu_row=row)`（包裹对象 + 子键单行），
    但 94935 的 Contains('id') 与 Equip::.ctor 都作用在**响应根**上，
    requiredKeys 也全是单行字段。按 evidence/requiredKeys 实现根级单行。

    成本：反汇编里 [x0+0x3c..0x48] 是**请求对象**的四个成本 int（客户端
    本地算），不是响应键；响应仍补 mp/ammo/mre/part 四键（Equip::.ctor
    只 get_Item 它认识的 20 键，多余键被忽略）。
    落账：_wallet_payable 校验 → 余额不足/5038 查无此 equip_id → 回 `{}`
    （不含 'id'，客户端走 ret 分支，不扣不发，绝不入包幽灵装备）；
    够则扣四资源 + _new_equip_row 入包，回该行。
    **冷却未实现**：official_baseline.json 有 next_core_recover_equip_time
    字段，但 94935 里没有时间闸门，客户端是否本地判定未实证 → 不实现，
    实机验证后再定形。
    """
    try:
        equip_id = int(req.get("equip_id") or 0)
    except (TypeError, ValueError):
        equip_id = 0
    cost = _equip_recover_cost(equip_id) if equip_id > 0 else None
    if not cost:
        state.log_note("Equip/coreRecoverEquip 未落账 equip_id=%r（5038/成本表"
                       "查不到）" % (req.get("equip_id"),))
        return {}

    def apply(d):
        ok, why = _wallet_payable(d, cost)
        if not ok:
            return {"why": why, "row": None}
        state.add_wallet(d, **{k: -v for k, v in cost.items()})
        return {"why": "", "row": _new_equip_row(d, equip_id)}

    res = state.mutate(apply, "Equip/coreRecoverEquip equip_id=%s" % equip_id)
    if not isinstance(res, dict) or res.get("why"):
        state.log_note("Equip/coreRecoverEquip 未落账 equip_id=%s 原因=%s"
                       % (equip_id, (res or {}).get("why")))
        return {}
    row = res.get("row") or {}
    resp = dict(row)
    resp.update({k: str(v) for k, v in cost.items()})
    state.log_note("Equip/coreRecoverEquip equip_id=%s -> 实例 %s 扣 %s"
                   % (equip_id, row.get("id"), cost))
    return resp


@handler("Equip/developCollectDel")
def equip_develop_collect_del(uid, req):
    """取消制造记录的收藏星标（装备制造记录页，EquipDevelopLog）。

    信封：**plain** —— RequestDelCollectHandle（meta 78573 / VA 0x33ae038）：
    0x033ae0bc `WWW::get_text` → 0x033ae0f0 `ConnectionController::CheckONE`
    → 0x033ae0f4 `tbz w0,#0` 失败 ret；成功 0x033ae0f8
    `EquipDevelopLog::set_isEquipCollect(x0, 0)` + Action::Invoke，
    **全程无 JsonData 调用** → 必须 return [] 并进 PLAIN_ACK_ROUTES
    （CheckONE 只认明文 ack，判据同 handlers.py:18583-18585 Equip/quickDevelop）。
    请求键：`log_id`（RequestDelCollect meta 78572 / VA 0x33addec，keyscan
    在 0x033aded8 实证）。响应键：无。
    L1 没有制造日志表（Equip/developLog 恒回 {"log_list": []}）→ 没有可
    取消标记的行，只留痕、不改状态。
    """
    state.log_note("Equip/developCollectDel log_id=%r（无日志表，仅留痕）"
                   % (req.get("log_id"),))
    _ensure_plain_ack("Equip/developCollectDel")
    return []


@handler("Equip/developEquip")
def equip_develop_equip(uid, req):
    """装备制造（工厂制造组第三个入口）。

    信封：**json**。证据来源：URL 字面量 tools/_simrecon_requrls_map.out:251
    static+0x7e0 'Equip/developEquip'，紧邻 :252 static+0x7e8
    'Equip/developMulti' / :253 static+0x7f0 'Equip/finishAllDevelop'，同属
    工厂制造组。**未找到专属 Request 类**（python tools/findmethod.py
    EquipmentDevelop 只回 RequestStartEquipmentDevelop 三方法），故请求/响应
    契约按同族 Equip/developMulti 定：
    请求键 = mp/ammo/mre/part/input_level/build_quick/build_heavy（meta 94921
    复核键序，见 equip_develop_multi docstring 开头）+ build_slot；
    响应 = meta 94922 契约（equip_ids 每元素 {slot, info{equip_id, fairy_id,
    type, passive_skill, quality_lv}}，见 equip_develop_multi docstring
    「响应（meta 94922 …）」段）+ _equip_result（docstring 列四键）的
    equip_with_user_add_list / equip_with_user_info /
    develop_equip_act_info / cost_item3_num。
    落账：直接转调 equip_develop_multi（本文件内同名 @handler 函数），两者
    落账口径一致（四资源×N、契约 item2×N、逐槽写 act/pending）。
    （交叉引用一律写函数名不写 handlers.py:NNNN：行号随插入/删改漂移，
    旧的四处行号引用已实测漂移失准。）
    """
    return equip_develop_multi(uid, req)


@handler("Equip/developLog")
def equip_develop_log(uid, req):
    """装备制造记录列表（制造记录页打开时请求）。

    信封：**json**。证据来源：RequestEquipDevelopLog 的请求侧 keyscan
    78793 在 0x03435a7c 取 'dev_type' 并 WritePropertyName；响应侧 keyscan
    78794 在 0x03435db0 取 'log_list' 后 `get_Item` + `get_Count` 遍历，
    每条喂 EquipDevelopLog::.ctor。
    请求键：`dev_type`。
    响应键：`log_list` —— 必须是**数组**（客户端直接 get_Count 遍历；缺键
    会抛 "The JsonData instance has to be initialized first"，同族实证见
    handlers.py:18891-18894）。
    L1 没有制造历史表（存档 l1.json 只有 equip_with_user_info /
    develop_equip_act_info / equip_preset_info）→ 回空数组，客户端 Count=0
    不崩、记录页为空（与 Equip/developCollectList handlers.py:18880 同判据）。
    """
    return {"log_list": []}


@handler("Equip/developLogCollect")
def equip_develop_log_collect(uid, req):
    """给制造记录加收藏星标（装备制造记录页，EquipDevelopLog）。

    信封：**plain** —— RequestCollectHandle（meta 78571，VA 0x33add04，0xe8
    字节；本条方法体：
    0x033addbc `ConnectionController::CheckONE` → 0x033addc0 `tbz w0,#0`
    失败 ret；成功 0x033addd8 tail-call `EquipDevelopLog::set_isEquipCollect(x0, 1)`，
    **全程无 JsonData 调用** → 必须 return [] 并进 PLAIN_ACK_ROUTES
    （判据同 handlers.py:18583-18585 Equip/quickDevelop）。
    请求键：`dev_uid`(0x033ad5f8) / `log_id`(0x033ad64c) / `log_info`
    (0x033ad67c)，后者的内层另带 dev_uname/dev_lv/equip_id —— 全部由
    RequestCollect meta 78570 实证（keyscan 78570）。
    响应键：无。L1 没有制造日志表（Equip/developLog 恒回空数组）→ 只留痕。
    """
    state.log_note("Equip/developLogCollect log_id=%r dev_uid=%r"
                   "（无日志表，仅留痕）"
                   % (req.get("log_id"), req.get("dev_uid")))
    _ensure_plain_ack("Equip/developLogCollect")
    return []


@handler("Equip/spProduceDevelop")
def equip_sp_produce_develop(uid, req):
    """特殊装备生产（RequestEquipSpProduceDevelop::SuccessJsonHandleData
    midx=109506 同族；本条是 midx=109502 / meta=95753）。

    信封：**json** 有硬证据 —— python tools/findmethod.py Produce 输出
    RequestEquipSpProduceDevelop.SuccessJsonHandleData midx=109502 meta=95753，
    方法名以 SuccessJsonHandleData 结尾（任务书定的信封判据）。
    **方法体在磁盘上是密文**：python tools/dis_one.py 95753 --max 20 只回一行
    （无指令）；python tools/keyscan.py 95753 --all 与
    GF_META=memfix python tools/lit_slot.py --scan 95753 均零键。
    故请求/响应键名**无实证**，按同族 Equip/produceDevelop
    （handlers.py:36906 直接转调 start_equip_develop）与 _equip_result 定契约：
    请求键 mp/ammo/mre/part/input_level/build_slot/build_quick/build_heavy
    （见 handlers.py:18326-18332）；
    响应 equip_with_user_add_list / equip_with_user_info /
    develop_equip_act_info / cost_item3_num / equip_id
    （handlers.py:18531-18539 + 18392-18393）。
    **键名置信度低于其余六条**（契约 confidence=medium）。
    落账：转调 equip_produce_develop → start_equip_develop，与 Equip/develop
    同一口径（扣四资源 + 契约、Roll 5038、写 act/pending）。
    """
    return equip_produce_develop(uid, req)


@handler("Equip/spProduceRecover")
def equip_sp_produce_recover(uid, req):
    """特殊装备生产回收（RequestEquipSpProduceRecover）。

    信封：**json** 有硬证据 —— python tools/findmethod.py Produce 输出
    RequestEquipSpProduceRecover.SuccessJsonHandleData midx=109506 meta=95744，
    方法名以 SuccessJsonHandleData 结尾。URL 字面量见
    tools/_simrecon_requrls_map.out:425 static+0xd50 'Equip/spProduceRecover'
    （紧邻 :424 static+0xd48 'Equip/produceRecover'）。
    **方法体同样加密**：python tools/dis_one.py 95744 零指令；
    python tools/keyscan.py 95744 --all 与
    GF_META=memfix python tools/lit_slot.py --scan 95744 零键。
    请求侧 RequestEquipSpProduceRecover.Request（meta 95743）反汇编零指令 →
    请求键不可知，按同族 Equip/produceRecover（handlers.py:18309「实抓无参
    查询」）定空参。
    响应键：复用 handlers.py:18313-18316 的六键空表口径
    （equip_with_user_recover_list / fairy_with_user_recover_list /
    recover_list / list / equip_with_user / user_info）。
    本地移植无待回收产物 → 回空表，客户端按空列表跳过。
    """
    return equip_produce_recover(uid, req)


# ---- 自律作战：5039 收益表 / act 行 / 8 键结算（CBT-08..10）-------------
# 5039 StcAuto_mission 列序（_table_meta.json）：
#   mission_id(0) team_effect(1) month_team_count(2) team_count(3)
#   mp/ammo/mre/part(4-7) duration(8) experience(9) expect_gun_level(10)
#   get_gun_num(11) gun_n_pool(12) gun_1_pool(13) limit_guns(14)
#   get_equip_num(15) equip_n_pool(16) equip_1_pool(17) limit_equips(18)
#   draw_event_id(19) get_component_num(20) component_n_pool(21)
#   component_1_pool(22) limit_component(23)
# 5039.json 本身不带 columns（只有 rows），列名从 _table_meta.json 取。
_AUTO_MISSION_INDEX = None
_AUTO_MISSION_SRC = None
_TABLE_META_CACHE = None


def _table_meta():
    global _TABLE_META_CACHE
    if _TABLE_META_CACHE is None:
        try:
            with open(os.path.join(STC_DIR, "_table_meta.json"), "r",
                      encoding="utf-8") as fh:
                _TABLE_META_CACHE = json.load(fh)
        except (OSError, ValueError):
            _TABLE_META_CACHE = {}
    return _TABLE_META_CACHE


def _auto_mission_row(mid):
    """5039 自律任务行（mission_id → 列名/值）；查不到回 None。"""
    global _AUTO_MISSION_INDEX, _AUTO_MISSION_SRC
    try:
        src = stc("5039")
    except (OSError, TypeError, ValueError):
        return None
    if src is not _AUTO_MISSION_SRC:
        cols = (_table_meta().get("5039") or {}).get("columns") or []
        idx = {}
        for row in (src.get("rows") if isinstance(src, dict) else src) or []:
            if row:
                idx[str(row[0])] = {cols[i]: row[i]
                                    for i in range(min(len(cols), len(row)))}
        _AUTO_MISSION_INDEX = idx
        _AUTO_MISSION_SRC = src
    return (_AUTO_MISSION_INDEX or {}).get(str(mid))


def _auto_mission_duration(mid):
    return max(1, _mi_int(_auto_mission_row(mid), "duration", 1))


def _auto_mission_max_number():
    """number 上限：game_config auto_mission_times（本档 "3,5" → 5）。"""
    vals = []
    for part in _game_config_str("auto_mission_times").split(","):
        part = part.strip()
        if part.isdigit():
            vals.append(int(part))
    return max(vals) if vals else 1


def _csv_ints(text):
    """'9,2,5,0' → [9, 2, 5]（0/空段跳过）。"""
    out = []
    for part in str(text or "").split(","):
        part = part.strip()
        if part.isdigit() and int(part) > 0:
            out.append(int(part))
    return out


def _auto_pick_pool(n_pool, one_pool, limit):
    """掉落池：重复池 gun_n_pool/equip_n_pool 优先，空则首通池；剔除 limit_*。"""
    banned = set(_csv_ints(limit))
    pool = [x for x in _csv_ints(n_pool) if x not in banned]
    if not pool:
        pool = [x for x in _csv_ints(one_pool) if x not in banned]
    return pool


def _parse_team_ids(value):
    if isinstance(value, list):
        return [str(x) for x in value if str(x).strip()]
    return [x.strip() for x in str(value or "").replace("|", ",").split(",")
            if x.strip()]


def _quick_auto_cost(duration):
    """quick_auto_mission_num "60:1;120:2;9999:3" → 本次快速自律消耗 item 数。"""
    for part in _game_config_str("quick_auto_mission_num").split(";"):
        kv = part.strip().split(":")
        if len(kv) != 2:
            continue
        try:
            if int(duration) <= int(kv[0]):
                return max(1, int(kv[1]))
        except ValueError:
            continue
    return 1


def _automission_team_guns(d, team_ids):
    teams = {str(t) for t in team_ids if str(t).strip()}
    if not teams:
        return []
    return [g for g in d.get("gun_with_user_info") or []
            if isinstance(g, dict) and str(g.get("team_id")) in teams]


def _automission_team_fairies(d, team_ids):
    teams = {str(t) for t in team_ids if str(t).strip()}
    rows = d.get("fairy_with_user_info") or {}
    if isinstance(rows, dict):
        rows = list(rows.values())
    if not teams:
        return []
    return [f for f in rows if isinstance(f, dict)
            and str(f.get("team_id")) in teams]


def _automission_gun_exp(row, gun, batches, team_count):
    """自律面板显示参战人形经验之和。1-1 单编制三人三次 = 180 + 150 + 150。"""
    from .battle_settle import (GUN_EXP_LEADER_BONUS, GUN_EXP_OVER_40_FLAT,
                                _gun_decay_factor)
    base = max(0, _mi_int(row, "experience")) * 10 / max(1, team_count)
    if not base:
        return 0
    # 自律衰减起点按推荐等级加 10 估算，高等级区间沿用战斗衰减。
    level = _mi_int(gun, "gun_level", 1)
    expected = _mi_int(row, "expect_gun_level")
    if expected > 0 and level > expected + 10:
        decay = _gun_decay_factor(level, expected + 10)
        if decay is None:
            return GUN_EXP_OVER_40_FLAT * batches
        base *= decay
    if _mi_int(gun, "location") == 1:
        base *= GUN_EXP_LEADER_BONUS
    links = max(1, _mi_int(gun, "number", 1))
    return int(base * (links + 1) / 2 + 0.5) * batches


def _automission_settle(d, mid, number, team_ids):
    """按 5039 发奖：四资源 / 指挥官经验 / 人形 / 装备 / 组件 / 全局经验。

    返回 RequestFinishAutoMissionHandler(0x2a8d104) 的 8 个键。条目形状按
    metadata 字面量（tools/meta_mem2.bin:336196-336474）：
      add_gun        {gun_with_user_id, gun_id}
      add_gun_exp    {gun_with_user_id, gun_exp, gun_life}
      add_fairy_exp  {fairy_with_user_id, fairy_exp}
      add_prize      {mission_auto_drop, PackageID}
    add_equip 的官方条目形状未抓全，先给 {equip_with_user_id, equip_id}；
    组件也放这里并附 component_id（客户端只按数量显示）。
    """
    out = {"success_number": 0, "add_user_exp": 0, "add_gun": [],
           "free_exp": 0, "add_equip": [], "add_prize": [],
           "add_gun_exp": [], "add_fairy_exp": []}
    row = _auto_mission_row(mid)
    batches = max(0, int(number or 0))
    if not row or batches <= 0:
        return out
    # 任务进度：自律作战完成（5188 auto_battle「自律作战」/bingo auto_mission
    # 「任意关卡完成自律作战」）。finishAutomission 与 quickAutoMission 共用本
    # 函数，两处入口都只在这一步之后才真正发奖，故在此记。
    # 按批次数记：一次结算 3 批 = 完成 3 次自律作战（batches 已在上面夹到
    # >=1，max(1,…) 只是口径兜底）。
    _quest_tick(d, "auto_battle", n=max(1, int(batches or 1)))
    # 资源 + 指挥官经验
    gain = {}
    for k in ("mp", "ammo", "mre", "part"):
        v = _mi_int(row, k) * batches
        if v:
            gain[k] = v
    if gain:
        state.add_wallet(d, **gain)
    user_exp = _mi_int(row, "experience") * batches
    user = state.ui(d)
    user["experience"] = str(int(user.get("experience") or 0) + user_exp)
    out["add_user_exp"] = user_exp
    out["free_exp"] = _add_free_exp(d, _free_exp_amount(user_exp))
    # 人形掉落
    gun_pool = _auto_pick_pool(row.get("gun_n_pool"), row.get("gun_1_pool"),
                               row.get("limit_guns"))
    for _ in range(_mi_int(row, "get_gun_num") * batches):
        if not gun_pool:
            break
        gid = random.choice(gun_pool)
        g = _new_gun_row(d, gid)
        d.setdefault("gun_with_user_info", []).append(g)
        _gun_collect_add(d, gid)
        out["add_gun"].append({
            "gun_with_user_id": int(g.get("id") or 0),
            "gun_id": int(gid),
        })
    # 装备掉落
    eq_pool = _auto_pick_pool(row.get("equip_n_pool"),
                              row.get("equip_1_pool"),
                              row.get("limit_equips"))
    for _ in range(_mi_int(row, "get_equip_num") * batches):
        if not eq_pool:
            break
        eq = _new_equip_row(d, random.choice(eq_pool))
        out["add_equip"].append({
            "equip_with_user_id": int(eq.get("id") or 0),
            "equip_id": int(eq.get("equip_id") or 0),
        })
    # 组件掉落
    comp_pool = _auto_pick_pool(row.get("component_n_pool"),
                                row.get("component_1_pool"),
                                row.get("limit_component"))
    comp_made = 0
    for _ in range(_mi_int(row, "get_component_num") * batches):
        if not comp_pool:
            break
        cid = random.choice(comp_pool)
        comp = _new_component_row(d, cid)
        comp_made += 1
        out["add_equip"].append({
            "equip_with_user_id": int(comp.get("id") or 0),
            "equip_id": int(cid),
            "component_id": int(cid),
        })
    # 任务进度：5188 identity=5「获取6个机动装甲组件」
    # （type=get_vehicle_component, count=6，官方文案）；按实际新建的组件行数
    # 记（每 _new_component_row 一次 +=1），无掉落/池空不记。
    if comp_made:
        _quest_tick(d, "get_vehicle_component", n=comp_made)
    # 每梯队平分基础战斗经验，按成员分别计算并仅返回实际入账值。
    team_count = len(set(_parse_team_ids(team_ids)))
    for g in _automission_team_guns(d, team_ids):
        gained = _automission_gun_exp(row, g, batches, team_count)
        credited = _advance_gun_exp(g, gained, d)
        out["add_gun_exp"].append({
            "gun_with_user_id": int(g.get("id") or 0),
            "gun_exp": credited,
            "gun_life": int(g.get("life") or 0),
        })
    fairy_gain = user_exp  # 保留既有妖精经验口径。
    for f in _automission_team_fairies(d, team_ids):
        try:
            old = int(f.get("fairy_exp") or 0)
        except (TypeError, ValueError):
            old = 0
        new = old + fairy_gain
        f["fairy_exp"] = str(new)
        f["fairy_lv"] = str(min(100, _fairy_lv_by_exp(new)))
        out["add_fairy_exp"].append({
            "fairy_with_user_id": int(f.get("id") or 0),
            "fairy_exp": int(fairy_gain),
        })
    # 抽奖事件（draw_event_id 非 0）
    draw = _mi_int(row, "draw_event_id")
    if draw:
        out["add_prize"].append({"mission_auto_drop": draw, "PackageID": draw})
    out["success_number"] = batches
    # team_effect 战力门槛：官方口径未校准（客户端 isResourceEnough 的口径尚未
    # 实机对照），本批只记录不拦截——避免把正常结算判成 0 收益。
    effect = _mi_int(row, "team_effect")
    if effect:
        print("[automission] mid=%s team_effect gate=%s (未拦截)" % (mid, effect),
              flush=True)
    return out


def _automission_result(mid, number, team_ids):
    """在 state.mutate 里结算并返回 8 键（调用方负责删 act 行）。"""
    def apply(d):
        return _automission_settle(d, mid, number, team_ids)

    return state.mutate(apply, "Automission settle id=%s number=%s teams=%s"
                              % (mid, number, team_ids))


@handler("Automission/finishAutomission")
def automission_finish(uid, req):
    """自律作战结算（CBT-09）。键名反汇编 RequestFinishAutoMissionHandler
    (0x2a8d104) 定案：success_number/add_user_exp/add_gun/free_exp/add_equip
    + add_prize/add_gun_exp/add_fairy_exp；缺后三者会在 get_Count 抛
    "JsonData instance has to be initialized"，卡住结算面板。

    收益按 5039：四资源×批次、experience×批次、get_gun_num/get_equip_num/
    get_component_num×批次抽池。批次 = act 行 number（到点完成）或
    elapsed//duration（未到点只结已完成批次）。
    """
    mid = int(req.get("auto_mission_id") or 0)
    now = state.now()
    def apply(d):
        rows = d.get("auto_mission_act_info") or []
        act = None
        for r in rows:
            if str(r.get("auto_mission_id")) == str(mid):
                act = r
                break
        if mid:
            rows = [r for r in rows if str(r.get("auto_mission_id")) != str(mid)]
        else:
            rows = []
        d["auto_mission_act_info"] = rows
        number = int((act or {}).get("number") or req.get("number") or 1)
        teams = _parse_team_ids((act or {}).get("team_ids")
                                if act is not None else req.get("team_ids"))
        done = number
        if act is not None:
            duration = _auto_mission_duration(mid)
            end_time = int(act.get("end_time") or 0)
            if end_time > now:
                start_time = end_time - duration * max(1, number)
                done = max(0, min(number, (now - start_time) // duration))
        if done > 0:
            return _automission_settle(d, mid, done, teams)
        return {"success_number": 0, "add_user_exp": 0, "add_gun": [],
                "free_exp": 0, "add_equip": [], "add_prize": [],
                "add_gun_exp": [], "add_fairy_exp": []}

    res = state.mutate(apply, "Automission/finishAutomission id=%s" % mid)
    d = state.load()
    res["auto_mission_act_info"] = d.get("auto_mission_act_info", [])
    res["user_info"] = state.ui(d)
    return res


_SANGVIS_CHIP_FALLBACK = {
    1001: (1000, 300, '30001:1', 0), 1002: (1000, 600, '30002:1', 0),
    1003: (1000, 1800, '30003:1,2', 0), 1004: (1000, 3600, '30005:1', 0),
    1005: (1000, 2400, '30004:1', 0), 2003: (1000, 2400, '', 0),
    2004: (1000, 3600, '', 0), 3001: (1000, 300, '', 0),
    3002: (1000, 300, '', 0), 3003: (1000, 1200, '', 0),
    3004: (1000, 2400, '', 0), 3005: (1000, 1800, '', 0),
    3006: (1000, 1800, '', 0), 4001: (1000, 300, '', 0),
}


def _squad_row(d, key):
    """squad_with_user_info 是 dict（键=行 id，值行内还有 squad_id）。"""
    squads = d.get("squad_with_user_info") or {}
    if not isinstance(squads, dict):
        return None
    row = squads.get(str(key))
    if row is not None:
        return row
    for r in squads.values():
        if str(r.get("squad_id")) == str(key):
            return r
    return None


def _squad_tables(d):
    """训练类端点统一的响应块（客户端按整表替换）。"""
    return {"squad_with_user_info": d.get("squad_with_user_info", {}),
            "squad_train_act_info": d.get("squad_train_act_info", []),
            "squad_skill_act_info": d.get("squad_skill_act_info", {}),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


# 快速修复契约 = item_with_user_info.item_id 4（L1 实测数量 5723，与修复界面
# 右上角「快速修复 5723」一致，2026-10-05）。
QUICK_FIX_ITEM = 4
# 修好后的生命：**大数哨兵**。服务端没有「等级→最大生命」的表（在客户端
# `GF.Battle.Gun::GetMaxLifeByNumber` 里），但客户端显示时会把 L1 的 life
# 截到上限——实测把 life 写成 9999 后 9A-91 显示 550/550、SPP-1 显示 38/38
# （2026-10-05）。所以「修满」= 把 life 写成超过任何上限的大数即可。
# （现在服务端有 fixcost.max_life，写 maxLife 更干净，但大数哨兵行为不变，
# 保留旧口径避免牵连。）
FIX_LIFE_FULL = 99999


def _fix_rows(l1):
    """fix_act_info 行列表（L1 原生键；行 schema 见 gun_fix_guns 的 docstring）。"""
    return l1.setdefault("fix_act_info", [])


def _free_fix_slot(l1):
    """第一个空闲槽位（1..max_fix_slot），满了返回 None。"""
    used = set()
    for r in _fix_rows(l1):
        try:
            used.add(int(r.get("fix_slot") or 0))
        except (TypeError, ValueError):
            pass
    cap = 5
    try:
        cap = int((l1.get("user_info") or {}).get("max_fix_slot") or 5)
    except (TypeError, ValueError):
        pass
    for s in range(1, cap + 1):
        if s not in used:
            return s
    return None


def settle_fixes(l1):
    """结算到期的修复：`fix_end_time` 非 0 且已过期 → 生命补满，并摘掉
    对应的 `fix_act_info` 行（槽位随结算清空）。

    调用点：登录（Index/index，gfserver.py）与修复开始。真实服务端是在
    定时器到点时把 life 写满；本地移植没有常驻定时器，就在下次登录时补算。
    """
    now = state.now()
    n = 0
    done = set()
    active_repairs = {str(r.get("gun_with_user_id")) for r in _fix_rows(l1)}
    for g in l1.get("gun_with_user_info") or []:
        try:
            end = int(g.get("fix_end_time") or 0)
            life = int(g.get("life") or 0)
        except (TypeError, ValueError):
            continue
        if end and end <= now and str(g.get("id")) in active_repairs:
            g["life"] = str(_gun_max_hp(g))
            done.add(str(g.get("id")))
            n += 1
    if done:
        l1["fix_act_info"] = [r for r in _fix_rows(l1)
                              if str(r.get("gun_with_user_id")) not in done]
    return n


def _fixes_due(l1):
    now = state.now()
    active_repairs = {str(r.get("gun_with_user_id")) for r in _fix_rows(l1)}
    for g in l1.get("gun_with_user_info") or []:
        try:
            end = int(g.get("fix_end_time") or 0)
            life = int(g.get("life") or 0)
        except (TypeError, ValueError):
            continue
        if end and end <= now and str(g.get("id")) in active_repairs:
            return True
    return False


def settle_fixes_now():
    """登录时的到期修复结算（没有到期项就不写盘）。"""
    if not _fixes_due(state.load()):
        return 0
    return state.mutate(settle_fixes, "settleFixes: 到期修复补满生命")


@handler("Dorm/giftToSangvis")
def dorm_gift_to_sangvis(uid, req):
    """铁血送礼（实抓 10-15 10:48:25 {user_id, item_id, sangvis_with_user_id, num}，
    例：400001 ×1086；另有 100003 三单）。

    客户端（RequestSangvisGiveGift::SuccessJsonHandleData，VA 0x282a994）只读两键：
      · `add_favor`（int，Contains 守卫）→ `Gun::set_favor(get_favor()+add_favor)`；
      · `sangvis_exp`（int，Contains 守卫）→ 走虚表槽 0x218 的
        `SangvisGun::set_experience`（**赋值语义**，且内部 `Mathf::Min(arg,
        max_sangvis_exp)` 钳位 ⇒ 必须发**绝对值**，不是增量）；
      · 可选第三键 `all_favorup_sangvis`：[{sangvis_with_user_id, favor_afteradd}]
        —— DormController::SettleDormFavor（VA 0x2bca430）把 favor 设为**绝对值**，
        handler 末尾无条件调用（缺键安全跳过）。
    旧实现只读 5087 下标 4（favor），**没读下标 13（exp）**：400001 的 favor=0 →
    add=0，于是 1086 个突击成长存储牒被吃掉、经验 0（实抓用例），且响应缺
    add_favor/sangvis_exp → 客户端本地 favor/exp 不刷新、sangvis_level 永不变化。

    G-S5 加固同 dorm_gift_to_gun：脏参数/未知道具/库存不足 → {"status": 0} 且零改动；
    在锁内先算好感和经验增量。两者均为零时拒单，由网关阻断本地扣减。

    **未做的一处**：rules③ 要求「同步 life」（客户端按新旧等级上限按比例重算），
    但「等级 → 最大生命」的表在客户端（GF.Battle.Gun::GetMaxLifeByNumber），
    server/data/stc 下没有、L1 行里也没有 max_life 字段 ⇒ 服务端算不出新上限，
    故不动 life（见本批 blocked）。
    """
    try:
        item_id = int(req.get("item_id") or 0)
        raw_num = req.get("num")
        num = 1 if raw_num in (None, "") else int(raw_num)
    except (TypeError, ValueError):
        return {"status": 0}
    if num < 1:
        return {"status": 0}
    sv_key = str(req.get("sangvis_with_user_id") or "")
    vals = _gift_row_vals(item_id)
    if vals is None:
        return {"status": 0}
    favor, exp_per = vals
    add = favor * num
    exp_add = exp_per * num

    def apply(d):
        row = None
        for s in d.get("sangvis_with_user_info") or []:
            if str(s.get("id")) == sv_key:
                row = s
                break
        if row is None:
            raise _GiftReject
        gain = _gift_favor_gain(row, add)
        favor_now = _fi_int(row.get("favor")) + gain
        exp_now = _fi_int(row.get("sangvis_exp"))
        credited = 0
        if exp_add > 0 and _fi_int(row.get("sangvis_level")) < _game_config_int("sangvis_lv_max", 100):
            cap = _game_config_int("max_sangvis_exp", SANGVIS_MAX_EXP_DEFAULT)
            credited = max(0, min(exp_add, cap - exp_now))
        if not (gain or credited) or not _gift_consume(d, item_id, num):
            raise _GiftReject
        if gain:
            row["favor"] = str(favor_now)
        if credited:
            exp_now += credited
            row["sangvis_exp"] = str(exp_now)
            row["sangvis_level"] = str(_sangvis_level_of(exp_now))
        # 任务进度：5188 identity=21「赠送 N 次礼物」（type=gift, count=1）。
        # 与 Dorm/giftToGun 同口径；铁血送礼也算「送礼」。
        _quest_tick(d, "gift")
        return {"favor": favor_now, "exp": exp_now, "add": gain}

    try:
        out = state.mutate(apply, "Dorm/giftToSangvis sv=%s item=%d num=%d"
                           % (sv_key, item_id, num))
    except _GiftReject:
        return {"status": 0}
    d = state.load()
    try:
        sv_id = int(sv_key)
    except (TypeError, ValueError):
        sv_id = 0
    return {"add_favor": int(out.get("add") or 0),
            "sangvis_exp": int(out.get("exp") or 0),
            "all_favorup_sangvis": [{"sangvis_with_user_id": sv_id,
                                     "favor_afteradd": int(out.get("favor") or 0)}],
            # 以下整表键客户端不读（旧口径），保留无害
            "sangvis_with_user_info": d.get("sangvis_with_user_info", []),
            "gift_with_user_info": d.get("gift_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


@handler("Equip/presetList")
def equip_preset_list(uid, req):
    """读装备预设列表（RequestGunEquipPresetInfo，SuccessJsonHandleData
    meta 95761 / VA 0x2e98df8）。

    **响应必须是 JSON 数组**（不进 PLAIN_ACK_ROUTES，'#'+gzip 信封）：
      [{"gun_with_user_id":<long>,"preset_no":<int>,
        "equip1":"<实例id>-<equip_id>","equip2":…,"equip3":…}, …]
    equipN 三键必须齐全：客户端按 '-' Split 后 Int64/Int32.Parse
    （crashlog.txt:12133 实证：未注册兜底对象 → 「Instance of JsonData is
    not a dictionary」）。空槽/装备已不存在回 "0-0"；无记录回 []。
    """
    gun_key = str(req.get("gun_with_user_id") or "")
    d = state.load()
    equips = d.get("equip_with_user_info")
    if not isinstance(equips, dict):
        equips = {}
    rows = []
    for r in d.get("equip_preset_info") or []:
        if not isinstance(r, dict):
            continue
        if str(r.get("gun_with_user_id") or "") != gun_key or not gun_key:
            continue
        try:
            preset_no = int(r.get("preset_no") or 0)
        except (TypeError, ValueError):
            preset_no = 0
        eq = r.get("equips") if isinstance(r.get("equips"), dict) else {}
        row = {"gun_with_user_id": int(gun_key), "preset_no": preset_no}
        for i in (1, 2, 3):
            try:
                eid = str(int(eq.get("equip%d" % i) or 0))
            except (TypeError, ValueError):
                eid = "0"
            if eid == "0":
                row["equip%d" % i] = "0-0"
                continue
            erow = equips.get(eid)
            if not isinstance(erow, dict) or str(erow.get("equip_id") or "0") in ("", "0"):
                # 装备实例已不在库（被吃/被删）：当空槽回 "0-0"，
                # 别让客户端拿着不存在的实例 id 去用。
                row["equip%d" % i] = "0-0"
                continue
            row["equip%d" % i] = "%s-%s" % (eid, erow["equip_id"])
        rows.append(row)
    rows.sort(key=lambda r: r["preset_no"])
    return rows


@handler("Equip/preset")
def equip_preset_save(uid, req):
    """保存装备预设（RequestSaveEquipRecord）。

    实抓（requests.log:165885）：
      {"gun_with_user_id":419284751,"preset_no":0,
       "equips":{"equip1":122807406,"equip2":0,"equip3":0}}
    equips 值是装备实例 id（0=空槽）。按 (gun_with_user_id, preset_no) 覆盖
    写 L1 equip_preset_info（新键）。响应明文 ack []（真正穿装备走的是
    Equip/gunEquip，本端点只留档）。
    """
    gun_key = str(req.get("gun_with_user_id") or "")
    try:
        preset_no = int(req.get("preset_no") or 0)
    except (TypeError, ValueError):
        preset_no = 0
    eqs = req.get("equips")
    if not isinstance(eqs, dict):
        eqs = {}
    vals = {}
    for i in (1, 2, 3):
        try:
            vals["equip%d" % i] = int(eqs.get("equip%d" % i) or 0)
        except (TypeError, ValueError):
            vals["equip%d" % i] = 0

    def apply(d):
        rows = d.get("equip_preset_info")
        if not isinstance(rows, list):
            rows = d["equip_preset_info"] = []
        me = _preset_uid(d, uid)
        rows[:] = [r for r in rows
                   if not (str(r.get("gun_with_user_id") or "") == gun_key
                           and int(r.get("preset_no") or 0) == preset_no)]
        rows.append({"user_id": me, "gun_with_user_id": gun_key,
                     "preset_no": preset_no, "equips": vals})
        return vals

    state.mutate(apply, "Equip/preset gun=%s no=%d equips=%r"
                 % (gun_key, preset_no, vals))
    state.log_note("Equip/preset gun=%s no=%d 落库 equip1..3=%s/%s/%s"
                   % (gun_key, preset_no, vals["equip1"], vals["equip2"],
                      vals["equip3"]))
    return []


