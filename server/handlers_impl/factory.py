"""handlers.py 工厂/装备/制造域原文搬运：建造/开发(写)、制造公式池(G10)、格纳库写操作 10 条补齐、B1 装备/誓约/扩编/送礼、装备强化(Equip/eatEquip)、装备校准(Equip/adjust)、工厂·人形七节（源：server/handlers.py 11622-12234 / 12619-12634 / 30175-30801 / 31775-32061 / 32064-32445 / 32448-32760 / 32763-34168；_arg_int/_gun_row_by_id/_game_config_str 三处定义已上提 .common 未搬，段内混入的 Friend/teamGuns 四函数留在原文件）。"""
import json
import math
import os
import random

import state
from .common import _rb_tick

from .common import _advance_gun_exp, _gun_max_hp, _adjust_gun_hp, _gun_growth_cap
from .common import l1, stc, handler, _cache, _lock, _arg_int, _game_config_str, _gun_row_by_id, _stc_rows, _stc_zip_rows, _item_num, _ensure_plain_ack, _package, _prize_package, _grant_package, _game_config_int, _quest_tick, _env_int, _fi_int, _stc_objs, _gun_collect_add, _new_gun_row

# ---------------------------------------------------------------- 建造/开发（写）

def _gun_5005(gun_id):
    table = stc("5005")
    for r in (table["rows"] if isinstance(table, dict) else table):
        if r[0] == int(gun_id):
            return r
    return None


GUN_COLLECT_KEY = "gun_collect"


def _gun_collect_ids(d):
    """user_info.gun_collect → (有序 id 列表, set)；空/非数字/重复都丢掉。"""
    raw = str((d.get("user_info") or {}).get(GUN_COLLECT_KEY) or "")
    out, seen = [], set()
    for tok in raw.split(","):
        tok = tok.strip()
        if tok.isdigit() and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out, seen


def _gun_collect_migrate(d):
    """一次性迁移：把 gun_with_user_info 的全部 gun_id 补进收集串。

    解决历史档「持有但未收集」（如 1006/1008/20029）。已有收集串原样保留
    （官方档遗留的“收集未持有”不动）。返回新增数量。
    """
    n = 0
    for r in d.get("gun_with_user_info") or []:
        if isinstance(r, dict) and _gun_collect_add(d, r.get("gun_id")):
            n += 1
    return n


def _gun_collect_due(d):
    _, seen = _gun_collect_ids(d)
    for r in d.get("gun_with_user_info") or []:
        gid = str(r.get("gun_id") or "").strip() if isinstance(r, dict) else ""
        if gid.isdigit() and gid not in seen:
            return True
    return False


def settle_gun_collect(d):
    """登录/主页的收集串迁移（幂等）。"""
    return _gun_collect_migrate(d)


def settle_gun_collect_now():
    """没有缺口就不写盘。"""
    if not _gun_collect_due(state.load()):
        return 0
    return state.mutate(settle_gun_collect,
                        "settleGunCollect: 图鉴收集串迁移")


QUICK_DEVELOP_ITEM = 3       # 快速制造契约（5000 行 3 code="Quick_Develop"）
# 制造栏位数：装备与妖精共用 max_equip_build_slot（正常存档 8），人形用
# max_build_slot（正常 6）。存档读不到该键时 `_multi_slots` 用它当硬上界，
# 防 start>1 落出越界槽号；硬上界**按调用方传**（装备/妖精用这里的默认
# 8，人形链显式传 6），避免字段缺失时人形借装备的 8 接受槽 7/8。
_MULTI_SLOTS_HARD_CAP = 8


def _pay_quick_item(d, need):
    """扣快速制造契约（item 3）：**必须扣满**，返回 (paid, ok)。

    旧实现是「持有点到为止」（`paid = min(have, need)`）→ 契约 0 张也能把
    制造直接完成，等于免费出货；`state.add_item` 还会把库存写成负数。
    现在库存不足时**一张都不扣**（paid=0, ok=False），由调用方拒绝发放
    产物、不清 act/pending —— 见 _collect_build / _collect_equip /
    _collect_fairy 与两个 quickDevelop 明文 ack 端点。
    need<=0 = 无需付费，返回 (0, True)。
    """
    need = int(need or 0)
    if need <= 0:
        return 0, True
    have = _item_num(d, QUICK_DEVELOP_ITEM)
    if have < need:
        state.log_note("快速制造契约(3) 不足：需 %d 有 %d，本次不扣不发放"
                       % (need, have))
        return 0, False
    state.add_item(d, QUICK_DEVELOP_ITEM, -need)
    return need, True


def _contract_payable(d, item_id, need):
    """制造契约（item 1/2）余量校验：返回 (ok, why)。

    所有制造入口都是 `state.add_item(d, item, -N)` 直接扣，库存 0 张时会写成
    负数（= 白送一次制造）。这里在**任何落账动作之前**先查够不够，不足整单
    拒绝（不扣资源、不写 act/pending、不出货）。need<=0 视为无需付费。
    """
    need = int(need or 0)
    if need <= 0:
        return True, ""
    have = _item_num(d, item_id)
    if have < need:
        return False, "no-contract:%d need=%d have=%d" % (item_id, need, have)
    return True, ""


def _collect_build(d, slot, quick):
    """取出该口的枪 → 建 gun 行 → 清房间计时 + 移除 develop_act_info 行。

    领取闸门见 _collect_gate：已完成（start_time + 5005 建造时长 <= now）
    直接领；未完成时只有 quick 为真且快速契约够才领（quick 为真 = 调用方
    已确认本次是「付费跳倒计时」）。不满足 → 返回 (None, None, 0)，不发放
    产物、不清 act/pending，槽位原样留着等倒计时结束。
    quick=True **只在真正领到产物后**扣一张快速制造契约（item 3）；契约
    不足（_pay_quick_item 回 ok=False）同样不发放、不清 act/pending。
    G9：pending 丢了时回退 develop_act_info 的 gun_id（老 act 行也能领）。
    返回 (gun_row, room_row, paid_item3)。"""
    allowed, pay_quick = _collect_gate(d, "gun", slot, quick, 1)
    if not allowed:
        return None, None, 0
    pending = d.get("_build_pending") or {}
    try:
        gun_id = int(pending.get(str(slot), 0) or 0)
    except (TypeError, ValueError):
        gun_id = 0
    acts = d.get("develop_act_info") or []
    kept = []
    for a in acts:
        if isinstance(a, dict) and str(a.get("build_slot") or a.get("slot")) == str(slot):
            if not gun_id:
                try:
                    gun_id = int(a.get("gun_id") or 0)
                except (TypeError, ValueError):
                    gun_id = 0
            continue
        kept.append(a)
    if not gun_id:
        return None, None, 0
    paid = 0
    if pay_quick:
        paid, ok = _pay_quick_item(d, 1)
        if not ok:
            # 契约不足：不发放、不动 pending/act（只补不清）
            return None, None, 0
    pending.pop(str(slot), None)
    d["develop_act_info"] = kept
    gun_row = _new_gun_row(d, gun_id)
    d.setdefault("gun_with_user_info", []).append(gun_row)
    _gun_collect_add(d, gun_id)
    room = state.find_slot(d, "outhouse_establish_info",
                           room_id=str(slot), establish_type="101")
    if room is not None:
        room["build_tmp_data"] = None
    # build_num/build_starttime 与「剩余 act 条数」对齐（口径同
    # settle_develop_reconcile 的 _outhouse_want），别写成 0：还有别的槽在
    # 建造时写 0 会让登录对账每次都改回来（无谓写盘）。
    _sync_outhouse_build(d, "101")
    return gun_row, room, paid


def _gun_develop_resp(d, add_list=None, cost_item3=0, single=None):
    """人形建造领取类端点统一响应。

    契约（反汇编）：
    · RequestGetAllDevelopGun::SuccessJsonHandleData (meta 94916 / VA 0x2e8bf78)
      先取 `gun_with_user_add_list` 并 **直接 .Count**（缺失即
      InvalidOperationException「The JsonData instance has to be initialized
      first」，2026-11-15 实机 crashlog 证）；再取 `cost_item3_num`.Int 从
      UserInfo.quickDevelop 本地扣减；随后逐行读 `gun_with_user_id`(String→
      ToInt64) / `gun_id`(String→ToInt32) / `build_slot`(Int) 建 GunWithUser。
    · DevelopController::RequestFinishDevelopGunHandle (meta 78473 / VA
      0x24e86ac，**单个领取**走这里) 读的是 `jsonData["gun_with_user_add"]`
      **字典**再取 gun_with_user_id/gun_id —— 缺键时 get_Item 打在未初始化
      JsonData 上抛 InvalidOperationException「Instance of JsonData is not a
      dictionary」（同一轮实机 crashlog 证）。
    故：领取全部 → `gun_with_user_add_list`（数组）；单个 → `gun_with_user_add`
    （字典）。两者都只在真有产物时给，避免客户端建出 id=0 的假枪。
    """
    rows = []
    for r in add_list or []:
        if not isinstance(r, dict):
            continue
        r2 = dict(r)
        r2["gun_with_user_id"] = str(r.get("id"))
        rows.append(r2)
    resp = {"gun_with_user_add_list": rows,
            "cost_item3_num": int(cost_item3 or 0),
            "gun_with_user_info": d.get("gun_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "outhouse_establish_info": d.get("outhouse_establish_info", []),
            "develop_act_info": d.get("develop_act_info", []),
            "user_info": state.ui(d)}
    if single is not None and isinstance(single, dict):
        one = dict(single)
        one["gun_with_user_id"] = str(single.get("id"))
        resp["gun_with_user_add"] = one
    return resp


def _multi_costs(req):
    """批量制造请求 → 每单位 {mp,ammo,mre,part}（缺键回 0）。

    `costs` 形状未实抓（ask unresolved）：字典按单件处理；列表取第一条作
    单件；costs 里**明确缺的键**才从顶层 mp/ammo/mre/part 回填——明确给了
    0 的键是合法单件成本，不能被顶层值覆盖（否则 `costs={"part":0}` 会被
    顶层 part 回填放大）。请求没有 costs 键时整体回退到顶层四键。
    """
    keys = ("mp", "ammo", "mre", "part")
    out = {k: 0 for k in keys}
    raw = req.get("costs")
    src = None
    if isinstance(raw, dict):
        src = raw
    elif isinstance(raw, list) and raw:
        cands = [x for x in raw if isinstance(x, dict)]
        if cands:
            src = cands[0]
    if isinstance(src, dict):
        for k in keys:
            try:
                out[k] = max(0, int(src.get(k) or 0))
            except (TypeError, ValueError):
                pass
        # 只有 costs 明确缺的键才回填顶层；明确给了 0 的是合法单件成本
        for k in keys:
            if k not in src:
                try:
                    out[k] = max(0, int(req.get(k) or 0))
                except (TypeError, ValueError):
                    pass
        return out
    for k in keys:
        try:
            out[k] = max(0, int(req.get(k) or 0))
        except (TypeError, ValueError):
            pass
    return out


def _wallet_payable(d, cost):
    """四资源是否足够（负数请求一律拒绝）。返回 (ok, why)。"""
    for k, need in (cost or {}).items():
        if need < 0:
            return False, "negative:%s" % k
        if _wallet_num(d, k) < need:
            return False, "no-resource:%s need=%d have=%d" % (
                k, need, _wallet_num(d, k))
    return True, ""


def _multi_slots(d, start, num, max_slot, occupied, partial=False,
                 hard_cap=_MULTI_SLOTS_HARD_CAP, card_slots=False):
    """挑空槽：优先从 start 起连续；不满足则在整个区间挑任意空槽。

    partial（2026-11-20 复核补）：
      · False（默认）必须凑满 num 个，凑不满返回 None，调用方整单拒绝
        —— 人形 `Gun/developMulti` 与妖精 `Fairy/develop` 走这个口径：
        两条链的响应按实际数组长度处理（94913 循环 `gun_ids`），拒绝只是
        「这次没造」，不存在「白扣」。
      · True 凑不满就返回实有空槽（有几个给几个），一个都没有才 None
        —— 只有装备批量 `Equip/developMulti` 用：客户端在 94922 里
        **无条件**按 build_multi 本地扣四资源，整单拒绝 = 玩家白扣。

    为什么不能只认「从 start 连续」（2026-11-20 反汇编 + 实机定案）：
      · 客户端批量制造请求 `RequestBatchDevelopEquipment`（meta 94921）
        **没有 build_slot 字段**，所以本函数收到的 start 恒为兜底值 1；
      · 客户端点「开始制造」之前**不做空槽检查**（`FactoryResourceController::
        BatchDevelop` meta 79019 只查床位/核心/装备表容量）；
      · 客户端在 `SuccessJsonHandleData`（meta 94922）里**无条件**按
        build_multi 扣四资源（0x27dc8e8 起 `msub` → `set_mp`，同款四处）。
    所以「槽 1 被占就整单拒绝」= 玩家只扣资源不出货。设备
    l1.changes.log:1551 实证：
        15:11:17 Equip/developMulti n=1 quick=True -> 未落账 原因=slot-range

    槽号最终由服务端决定 —— 客户端只读响应里的 slot（94922 equip_ids[i].slot）。
    max_slot<=0（存档没读到栏位数）时用 hard_cap 当搜索上界继续找：整单拒绝
    口径（partial=False）仍返回 None；partial=True（装备批量）降级为实有空
    槽——官方 baseline（`max_equip_build_slot=''`）下客户端已无条件扣款，
    提前拒绝 = 白扣。
    hard_cap：max_slot 缺失时的兜底上界，**按调用方传**——装备/妖精共用
    max_equip_build_slot（默认 8），人形链必须传 6（max_build_slot 正常值），
    否则字段缺失时人形会接受槽 7/8。
    """
    n = max(1, int(num or 1))
    base = int(start or 1)
    try:
        hi = int(max_slot or 0)
    except (TypeError, ValueError):
        hi = 0
    try:
        cap_floor = int(hard_cap or 0)
    except (TypeError, ValueError):
        cap_floor = 0
    if cap_floor <= 0:
        cap_floor = _MULTI_SLOTS_HARD_CAP
    # hi<=0（存档没读到栏位数）时不能把上界检查整段关掉：那样 start>1 会
    # 落出 99/100 这种越界槽号（2026-11-20 独立复核 R3）。用调用方传的
    # 标准栏位数当硬上界；正常的装备/妖精存档这个键恒为 8，人形侧恒为 6
    # （人形调用点显式传 hard_cap=6），所以只在字段缺失的异常存档上生效。
    # 客户端批量请求不带 build_slot、start 恒 1，该分支实际不可达，这里
    # 只是兜住「存档坏了别写脏数据」。
    cap = hi if hi > 0 else cap_floor
    # card_slots：槽号是客户端 DevelopItemController 的「卡片号」而不是槽位号。
    # 客户端每个装备制造槽位有普通/重型**两张**卡，slotId 分别是 2n-1（普通，
    # actionType=1=Equipment）与 2n（重型，actionType=3=SpecialEqiupment）——
    # 见 DevelopUnlockedSlotController.Init 0x18211B8A3/0x18211B8AB
    # （developItemIOP.Init(id*2-1, 1, true)）与 0x18211B8C8/0x18211B8CC
    # （developItem16.Init(id*2, 3, type)）。服务端批量只能分配**奇数**，
    # 偶数会落到「装备重型制造」卡上（2026-11-21 用户报的 bug：普通批量
    # 制造的产物被归到废弃的装备重型制造）。max_slot 仍是槽位数，卡片号
    # 上界 = 2*max_slot-1；start 若来自客户端则保持其奇偶性（单件实抓 5）。
    step = 2 if card_slots else 1
    cap_cards = (cap * 2 - 1) if card_slots else cap
    want = []
    for i in range(n):
        s = base + i * step
        if s < 1 or s > cap_cards or str(s) in occupied:
            want = []
            break
        want.append(s)
    if want:
        return want
    # hi<=0：partial=False（人形/妖精整单拒绝口径）维持拒绝；partial=True
    # （装备批量，客户端已无条件扣款）继续用 cap 搜 free 槽并降级。
    if hi <= 0 and not partial:
        return None
    if card_slots:
        free = [s for s in range(1, cap_cards + 1, 2)
                if str(s) not in occupied]
    else:
        free = [s for s in range(1, cap_cards + 1) if str(s) not in occupied]
    if len(free) >= n:
        return free[:n]
    if not partial:
        return None
    return free or None


@handler("Gun/getAllDevelopGun")
@handler("Gun/finishAllDevelop")
@handler("Gun/finishAllDevelopGun")
def get_all_develop_gun(uid, req):
    """领取全部完成建造（工厂「领取全部」）。G9：接受
    isUseQuickBuild/if_quick；只对有产物的槽扣 item 3 并回实扣后的 item 表。

    只领「已完成」的槽（start_time + _develop_duration("gun", gun_id) <= now，
    见 _develop_collectible）。未完成的槽：请求 quick 为真且快速契约足够时
    才领，否则**跳过**（不领、不清 act/pending），倒计时结束再来领。
    """
    try:
        quick = bool(int(req.get("isUseQuickBuild") or req.get("if_quick") or 0))
    except (TypeError, ValueError):
        quick = False

    def apply(d):
        slots = list((d.get("_build_pending") or {}).keys())
        for a in d.get("develop_act_info") or []:
            if isinstance(a, dict):
                s = str(a.get("build_slot") or a.get("slot") or "")
                if s and s not in slots:
                    slots.append(s)
        rows = []
        paid = 0
        skipped = 0
        for slot in slots:
            # 领取闸门在 _collect_build 内部（_collect_gate）：未完成且没要
            # 快速/契约不足 → 返回空，这里计一次跳过，不清 act/pending。
            gun_row, _room, p = _collect_build(d, slot, quick)
            paid += p
            if gun_row:
                rows.append((slot, gun_row))
            else:
                skipped += 1
        if skipped:
            state.log_note("Gun/getAllDevelopGun 跳过未完成/无产物槽 %d 个"
                           % skipped)
        return rows, paid

    rows, paid = state.mutate(apply, "Gun/getAllDevelopGun quick=%s" % quick)
    state.log_note("Gun/getAllDevelopGun quick=%s -> n=%s paid_item3=%s"
                   % (quick, len(rows or []), paid))
    d = state.load()
    add = []
    for slot, r in rows or []:
        r2 = dict(r)
        r2["build_slot"] = int(slot)
        add.append(r2)
    return _gun_develop_resp(d, add, paid)


def _finish_develop_gun(uid, req, slot, quick):
    def apply(d):
        return _collect_build(d, slot, quick)

    gun_row, _room, paid = state.mutate(
        apply, "Gun/finishDevelop slot=%s quick=%s" % (slot, quick))
    state.log_note("Gun/finishDevelop slot=%s quick=%s -> gun=%s paid_item3=%s"
                   % (slot, quick, (gun_row or {}).get("gun_id"), paid))
    d = state.load()
    add = []
    if gun_row:
        r = dict(gun_row)
        r["build_slot"] = int(slot)
        add.append(r)
    return _gun_develop_resp(d, add, paid, single=(add[0] if add else None))


@handler("Gun/quickDevelop")
def gun_quick_develop(uid, req):
    """立即完成建造（只把计时器推到已完成，**不领产物**）。

    实机链路（2026-11-15 logcat + requests.log）：客户端点「立即完成」后发
    `Gun/quickDevelop {build_slot}`（响应走 CheckONE，必须明文 `[]`），
    **紧接着自动再发一次 `Gun/finishDevelop {build_slot}` 去领取**。
    所以这里只扣快速制造契约（item 3，有产物才扣）并把 develop_act_info 行的
    start_time 拨到过去，让产物留在槽位里等 finishDevelop 领——若在这里就领掉，
    紧随的 finishDevelop 没有产物、响应缺 `gun_with_user_add`，客户端
    DevelopController::RequestFinishDevelopGunHandle 会抛
    「Instance of JsonData is not a dictionary」（实机 crashlog 证）。
    """
    slot = str(int(req.get("build_slot") or 1))

    def apply(d):
        has = str(slot) in (d.get("_build_pending") or {})
        if not has:
            for a in d.get("develop_act_info") or []:
                if isinstance(a, dict) and str(
                        a.get("build_slot") or a.get("slot")) == str(slot):
                    has = True
                    break
        if not has:
            return 0
        paid, ok = _pay_quick_item(d, 1)
        if not ok:
            # 契约不足：不完成计时（act 行 start_time 保持原值），
            # 槽位留着继续倒计时，客户端本地扣的 1 由重登以服务端 L1 为准回补。
            return 0
        long_ago = state.now() - 86400 * 30
        for a in d.get("develop_act_info") or []:
            if isinstance(a, dict) and str(
                    a.get("build_slot") or a.get("slot")) == str(slot):
                a["start_time"] = str(long_ago)
        return paid

    paid = state.mutate(apply, "Gun/quickDevelop slot=%s" % slot)
    state.log_note("Gun/quickDevelop slot=%s paid_item3=%s（产物留给 finishDevelop）"
                   % (slot, paid))
    _ensure_plain_ack("Gun/quickDevelop")
    return []


@handler("Gun/finishDevelop")
@handler("Gun/finishDevelopGun")
def gun_finish_develop(uid, req):
    """单个领取（G9）：请求 {build_slot, if_quick/isUseQuickBuild}；
    if_quick 时才扣快速制造契约。"""
    slot = str(int(req.get("build_slot") or 1))
    try:
        quick = bool(int(req.get("if_quick") or req.get("isUseQuickBuild") or 0))
    except (TypeError, ValueError):
        quick = False
    return _finish_develop_gun(uid, req, slot, quick)


@handler("Gun/developMulti")
def gun_develop_multi(uid, req):
    """人形批量制造（客户端 RequestBatchDevelopGun 字段 costs/developNum）。

    从 build_slot 起连续占 N 个空槽；越界/占用**整单拒绝**（不部分落账）。
    四资源按 costs×N 扣，人形制造契约 item 1 扣 N；逐槽写 develop_act_info
    与 _build_pending。响应回 gun_ids + act/item/user 全表。
    """
    try:
        num = int(req.get("developNum") or req.get("develop_num")
                  or req.get("num") or 1)
    except (TypeError, ValueError):
        num = 1
    num = max(1, num)
    try:
        start = int(req.get("build_slot") or 1)
    except (TypeError, ValueError):
        start = 1
    per = _multi_costs(req)
    total = {k: v * num for k, v in per.items()}
    lv = _formula_input_level(req)
    heavy = int(req.get("build_heavy") or 0)

    def apply(d):
        if min(per.values()) <= 0:
            return {"why": "invalid-costs", "ids": []}
        max_slot = 0
        try:
            max_slot = int(state.ui(d).get("max_build_slot") or 0)
        except (TypeError, ValueError):
            max_slot = 0
        occupied = set((d.get("_build_pending") or {}).keys())
        for a in d.get("develop_act_info") or []:
            if isinstance(a, dict):
                occupied.add(str(a.get("build_slot") or a.get("slot") or ""))
        # 人形硬上界独立传 6（max_build_slot 正常值）：max_build_slot 缺失
        # 时不能借装备/妖精的默认 8 接受槽 7/8。
        slots = _multi_slots(d, start, num, max_slot, occupied, hard_cap=6)
        if slots is None:
            return {"why": "slot-range", "ids": []}
        # 四资源按 costs×N 扣：余额不足/负数同样整单拒绝（与 developMultiGun
        # 同口径，旧实现只查契约、资源会扣成负数）
        ok, why = _wallet_payable(d, total)
        if not ok:
            return {"why": why, "ids": []}
        # 人形制造契约 item 1 × num：不足整单拒绝（旧实现直接扣成负数）
        cok, cwhy = _contract_payable(d, 1, num)
        if not cok:
            return {"why": cwhy, "ids": []}
        ids = []
        acts = d.setdefault("develop_act_info", [])
        pending = d.setdefault("_build_pending", {})
        now = state.now()
        for s in slots:
            gid = roll_gun(per["mp"], per["ammo"], per["mre"], per["part"],
                           input_level=lv, build_heavy=heavy, costs=dict(per))
            ids.append(gid)
            pending[str(s)] = str(gid)
            acts[:] = [a for a in acts if str((a or {}).get("build_slot")
                                              or (a or {}).get("slot")) != str(s)]
            acts.append({"id": state.next_id(d, "develop_act_info"),
                         "develop_type": "0", "item_type": "0",
                         "build_slot": str(s), "start_time": str(now),
                         "gun_id": str(gid), "wish_gun": "0",
                         "is_produce": False})
        state.add_wallet(d, mp=-total["mp"], ammo=-total["ammo"],
                         mre=-total["mre"], part=-total["part"])
        state.add_item(d, 1, -num)
        # 任务进度：与 Gun/developMultiGun 同一口径（两条批量制造路由都在
        # 注册表里，客户端走哪条都算制造）。n=num 按件数记。
        _quest_tick(d, "develop_gun", "develop_all", n=num)
        if heavy:
            _quest_tick(d, "special_develop_gun", n=num)
        return {"why": "", "ids": ids}

    res = state.mutate(apply, "Gun/developMulti start=%s n=%s costs=%s"
                       % (start, num, total))
    if not isinstance(res, dict):
        res = {"why": "err", "ids": []}
    if res.get("why"):
        state.log_note("Gun/developMulti 未落账 start=%s n=%s 原因=%s"
                       % (start, num, res["why"]))
    print("[develop] Gun/developMulti start=%s n=%s costs=%s ids=%s %s"
          % (start, num, total, res.get("ids"), res.get("why")), flush=True)
    d = state.load()
    resp = _gun_develop_resp(d)
    resp["gun_ids"] = res.get("ids") or []
    resp["gun_id"] = (res.get("ids") or [0])[-1]
    return resp


GUN_TYPE_WEIGHTS = {1: 0.28, 2: 0.18, 4: 0.18, 3: 0.16, 5: 0.10, 6: 0.10}


# ---------------------------------------------------------------- 制造公式池（G10）
# 公式 id 只用于日志/后续 recommended_formula_id 接入，**不改变任何响应键**。
# 第二轮起：真公式池优先取 5068（StcRecommended_formula，见下方
# _formula_5068_*）；下表是 5068 未命中时的回退口径。
#   obtain_ids 的真实语义是"获取途径 id 列表"（5005 的 1/2/3 恰好近似
#   普通/重型/输入公式来源，5038 的 3000..3145、5115 的 39/315/511 是各类
#   来源），**不是普通/重型/特殊三态池标记**。
#   人形 5005：obtain 列 49（仅作来源近似），rank 列 10，type 列 9，
#              develop_duration 列 11；
#   装备 5038：obtain 列 51（来源过滤），rank 列 3，category 列 4，
#              develop_duration 列 33；
#   妖精 5115：rank 列 5，develop_duration 列 17（没有 5068 行；表不在盘时
#              用下方 54 行回退）。
# special_*_input 的 "1:3,20:5,50:10" = input_level 达到阈值时使用的特殊投入档；
# special_*_resource_range = "500,5000" 是特殊制造的资源区间（仅参考，不据此
# 拒绝请求——客户端本地已经算好并扣除，服务端只按请求值记账）。


# ================================================================ 格纳库写操作 10 条补齐（2026-11-19）
# 用户报「格纳库切换成机甲弹『程序运行错误！请重新登录！』」→ 缺的是
# Vehicle/preset 与 Vehicle/setDormVehicle 两条写端点（未注册时回
# '#'+gzip 兜底对象，明文 ack 路由 CheckONE 必败）。本批按契约取证
# 逐条定形；请求键名来自 Request 方法的 JsonWriter::WritePropertyName
# 槽位（lit_slot 0x7a52628='vehicle_id' / 0x7a3de38='if_quick' /
# 0x7a7d850='fix_vehicle_list' / 0x7b40f08='fix_slot_list' /
# 0x79d3d50='to_user_id'，2026-11-19 libil2cpp 静态复核）。
#
# 信封口径（契约 kind + 反汇编互验）：
#   · plain_ack 6 条（setDormVehicle/setVisit/unlockTechTree/fixFinish/
#     changeComponentLock/disassembleComponent）→ 明文 []，已同步登记
#     gfserver.PLAIN_ACK_ROUTES；
#   · Vehicle/fix 契约 kind=json：RequestVehicleStartFix::Request 实证
#     构造 JsonWWWResultHandler（0x27b4620，反汇编复核），走标准
#     '#'+gzip 信封、**不能**进 PLAIN_ACK_ROUTES；响应是 JSON 数组
#     （SuccessJsonHandleData 0x2379db4 起 get_Item(int) 逐项
#     SquadFixAction::.ctor(0x2e18bf4) → Vehicle::set_life(0x3b644f4)）。
#     行键序（SquadFixAction::.ctor，lit_slot 解出）：'id'（get_Long，
#     **无 Contains 守卫**）、'squad_with_user_id'（Contains 守卫）、
#     'vehicle_id'（Contains 守卫，get_Int≥1 → Vehicle::set_status(1)）、
#     'squad_fix_slot'（get_Int，**无守卫**）、'end_time'（get_Int，
#     **无守卫**）→ 三个无守卫键缺一即 NRE，回行时必须齐。
#   · Vehicle/preset 与 Vehicle/unlock：JsonWWWResultHandler，但 preset
#     的 SuccessJsonHandleData 无任何键依赖（回 {} 即可）；unlock 读
#     'vehicle_info'（Contains 守卫）→ new Vehicle::.ctor(json)。
#   · Vehicle/maintain 读 'visit_message'（Contains 守卫 → get_Int）。

def _vehicle_vmap(d):
    """vehicle_with_user_info（dict 键=实例 id）→ 规整 dict；坏形回 {}。"""
    vmap = d.get("vehicle_with_user_info") or {}
    return vmap if isinstance(vmap, dict) else {}


def _vehicle_row_by_instance(d, iid):
    """按实例 id 取自己的载具行（dict 键与行内 id 双口径匹配）。"""
    vmap = _vehicle_vmap(d)
    row = vmap.get(str(iid))
    if isinstance(row, dict):
        return row
    for r in vmap.values():
        if isinstance(r, dict) and str(r.get("id")) == str(iid):
            return r
    return None


def _vehicle_next_instance_id(d):
    """新载具实例 id = 现有最大实例 id + 1（L1 实测 72/3643 小数字风格）。"""
    best = 0
    for k in _vehicle_vmap(d):
        try:
            best = max(best, int(k))
        except (TypeError, ValueError):
            continue
    return str(best + 1)


def _vehicle_full_life(row):
    """载具满血值：L1 行的 life/hp（4050/450、4950/550 实测）取大者。

    本服没有载具受伤源，几乎不会触发修复；这里只按「life<hp 视为受损、
    修满 = max(life,hp)」的最小口径（契约未证实，勿按 9×hp 臆造倍率）。
    """
    life = _fi_int(row.get("life"), 0)
    hp = _fi_int(row.get("hp"), 0)
    return max(life, hp)


def _vehicle_fix_rows(l1):
    """vehicle_fix_act_info 行列表（本地移植新键，行 schema 照 Gun 的
    fix_act_info：fix_slot / vehicle_with_user_id / end_time）。"""
    rows = l1.setdefault("vehicle_fix_act_info", [])
    if not isinstance(rows, list):
        rows = l1["vehicle_fix_act_info"] = []
    return rows


def _vehicle_fix_slot_free(l1):
    """第一个空闲修复槽位（1..max_fix_slot），满了回 None（同 _free_fix_slot）。"""
    used = set()
    for r in _vehicle_fix_rows(l1):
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


def _vehicle_fix_duration(life, full):
    """载具修复时长（秒）。game_config fix_time_vehicle_HP = "20;1440;3600"
    语义未证实，按最小口径：第 1 个值 = 秒/点缺失、第 3 个值 = 封顶
    （契约未证实）。"""
    per = _game_config_floats("fix_time_vehicle_HP")
    per_hp = per[0] if per else 20.0
    cap = per[2] if len(per) > 2 else 3600.0
    missing = max(0, full - _fi_int(life, 0))
    if missing <= 0:
        return 0
    return max(1, min(int(missing * per_hp), int(cap)))


def _settle_vehicle_fixes(d):
    """到期载具修复结算：fix_end_time 已过 → life 补满 + 摘 act 行。

    与 settle_fixes（人形）同套路；顺路清掉指向已不存在实例的僵尸行。"""
    now = state.now()
    done = set()
    for r in _vehicle_fix_rows(d):
        try:
            end = int(r.get("end_time") or 0)
        except (TypeError, ValueError):
            continue
        row = _vehicle_row_by_instance(d, r.get("vehicle_with_user_id"))
        if row is None or (end and end <= now):
            done.add(id(r))
            if row is not None:
                row["fix_end_time"] = str(now)
                row["life"] = str(_vehicle_full_life(row))
    if done:
        d["vehicle_fix_act_info"] = [
            r for r in _vehicle_fix_rows(d) if id(r) not in done]
    return len(done)


def _vehicle_fix_row_payload(row, slot, end_time):
    """Vehicle/fix 响应数组行（SquadFixAction::.ctor 的无守卫键必须齐）。"""
    return {
        "id": _fi_int(row.get("id"), 0),
        "vehicle_id": _fi_int(row.get("vehicle_id"), 0),
        "squad_fix_slot": _fi_int(slot, 1),
        "end_time": _fi_int(end_time, 0),
    }


def _vehicle_req_ids(req, *keys):
    """请求里的实例 id 列表（fix_vehicle_list/component_list/lock/unlock…）。

    兼容裸数组、{"1":..} 对象、单值三种形状（客户端 JsonWriter 只写数组，
    但重放工具可能给对象/单值）。"""
    for key in keys:
        raw = req.get(key)
        if raw is None:
            continue
        if isinstance(raw, list):
            vals = raw
        elif isinstance(raw, dict):
            vals = list(raw.keys()) + [v for v in raw.values()
                                       if not isinstance(v, (dict, list))]
        else:
            vals = [raw]
        ids = [_fi_int(v, 0) for v in vals if not isinstance(v, dict)]
        ids = [i for i in ids if i]
        if ids:
            return ids
    return []


def _vehicle_preset_row(d, fuid, src_row):
    """vehicle_preset_info 行（官方 L1 恒 []，行 schema 契约未证实）。

    只抄载具行的「编成」字段（车型/乘组/部件串/科技树），数值字段不进
    预设——客户端 SuccessJsonHandleData 只做 GetPresetById 本地比对，
    请求体也无键（RequestSaveVehiclePreset::Request 无 JsonWriter 调用），
    所以行的用途是**重登后的预设展示**，字段宁少勿错。"""
    vid = _fi_int(src_row.get("vehicle_id"), 0)
    return {
        "user_id": str(_fi_int(fuid, 0)),
        "preset_id": str(len(d.get("vehicle_preset_info") or []) + 1),
        "vehicle_id": str(vid),
        "crew": str(src_row.get("crew") or ""),
        "component": str(src_row.get("component") or ""),
        "common_component": str(src_row.get("common_component") or ""),
        "locked_slots": str(src_row.get("locked_slots") or ""),
        "unlocked_nodes": _vehicle_unlocked_nodes(vid),
        "skill_id": _vehicle_skill_id(vid),
    }


def _vehicle_default_preset_row(d, fuid):
    """vehicle_preset_info 为空时的默认预设行：优先当前展示车型
    （user_friend_info.vehicle_id，格纳库切换机甲就是改这个键），
    否则第一辆；按 _vehicle_row 造合法行再取编成字段。"""
    want = _fi_int((d.get("user_friend_info") or {}).get("vehicle_id"), 0)
    rows = [r for r in _vehicle_vmap(d).values() if isinstance(r, dict)]
    src = next((r for r in rows
                if _fi_int(r.get("vehicle_id"), 0) == want), None)
    if src is None and rows:
        src = rows[0]
    if src is None:
        return None
    return _vehicle_preset_row(d, fuid, src)


@handler("Vehicle/preset")
def vehicle_preset(uid, req):
    """保存载具预设（格纳库→编成预设，RequestSaveVehiclePreset::Request
    midx=110132 / SuccessJsonHandleData midx=110133）。

    契约：响应**无键依赖**（SuccessJsonHandleData 无 get_Item/get_String/
    get_Int、无字符串字面量，只要求能被 JsonWWWResultHandler 解析成
    JsonData）→ 回空对象 {}；请求体无键（Request 方法无 JsonWriter
    调用，反汇编复核 0x2830acc），预设内容由客户端本地提交。
    本地移植口径：把当前展示载具（user_friend_info.vehicle_id）固化成一条
    预设行追加进 vehicle_preset_info（上限 vehicle_preset_max=10）；
    首次（vehicle_preset_info 为空）先按 vehicle_with_user_info 生成
    默认预设行（实现要求 3）。行 schema 契约未证实（见 _vehicle_preset_row）。
    """

    def apply(d):
        _settle_vehicle_fixes(d)
        rows = d.setdefault("vehicle_preset_info", [])
        if not isinstance(rows, list):
            rows = d["vehicle_preset_info"] = []
        fuid = _self_friend_uid(d)
        made = []
        if not rows:
            row = _vehicle_default_preset_row(d, fuid)
            if row is not None:
                rows.append(row)
                made.append(row["preset_id"])
        want = _fi_int((d.get("user_friend_info") or {}).get("vehicle_id"), 0)
        src = next((r for r in _vehicle_vmap(d).values()
                    if isinstance(r, dict)
                    and _fi_int(r.get("vehicle_id"), 0) == want), None)
        if src is None:
            return made
        max_preset = _game_config_int("vehicle_preset_max", 10) or 10
        new_row = _vehicle_preset_row(d, fuid, src)
        for r in rows:
            if isinstance(r, dict) and str(r.get("vehicle_id")) == \
                    new_row["vehicle_id"]:
                r.update(new_row)
                return made
        if len(rows) >= max_preset:
            rows.pop(0)
        rows.append(new_row)
        made.append(new_row["preset_id"])
        return made

    made = state.mutate(apply, "Vehicle/preset 预设行落库")
    print("[vehicle] preset preset_id=%s" % (made or []), flush=True)
    return {}


@handler("Vehicle/setDormVehicle")
def vehicle_set_dorm_vehicle(uid, req):
    """格纳库切换展示机甲（RequestSetDormVehicle::Request midx=110162）。

    请求 {"vehicle_id": N}（WritePropertyName 槽 0x7a52628='vehicle_id'，
    单键）。客户端 SuccessHandleData 只 CheckONE 后把 dormShowVehicle 写
    回本地，**响应无键** → 明文 ack []（PLAIN_ACK_ROUTES 已登记）。
    服务端口径：user_friend_info.vehicle_id 是车间「当前展示」车型的
    唯一锚（_vehicle_self_payload 读它选行），必须落账，否则重登后格纳库
    回显旧车型（这正是用户报的「切换成机甲」）。车型未解锁时也照写
    （客户端本地已切换，回滚反而更糟），留痕备注。
    """
    vid = _fi_int(req.get("vehicle_id") or req.get("vehicle_with_user_id")
                  or req.get("vid"), 0)
    if vid <= 0:
        return []

    def apply(d):
        owned = {str(_fi_int(r.get("vehicle_id"), 0))
                 for r in _vehicle_vmap(d).values() if isinstance(r, dict)}
        fi = d.setdefault("user_friend_info", {})
        old = _fi_int(fi.get("vehicle_id"), 0)
        fi["vehicle_id"] = str(vid)
        return "dorm vehicle %s -> %s%s" % (
            old, vid, "" if str(vid) in owned else "（车型未解锁，仍照写）")

    note = state.mutate(apply, "Vehicle/setDormVehicle 落账")
    state.log_note("Vehicle/setDormVehicle -> %s" % note)
    print("[vehicle] setDormVehicle %s" % note, flush=True)
    return []


@handler("Vehicle/setVisit")
def vehicle_set_visit(uid, req):
    """车间「允许参观」开关（RequestAllowVisitVehicleRoom::Request
    midx=109235，请求体只有 is_vehicle_visit 一个键，契约已证）。

    响应体内容完全不被读取（SuccessHandleData 无 get_text/无 CheckONE/
    无 JsonData，契约同证），但该路由构造的是 WWWResultHandler 明文
    ack → 必须 [] 且登记 PLAIN_ACK_ROUTES（否则 '#'+gzip 解出非 "[]"，
    走 ProcessExceptionReport 弹「程序运行错误」——与其他明文 ack 同因）。
    落账：user_friend_info.is_vehicle_visit（Vehicle/visitInfo 读它）。
    """
    val = _fi_int(req.get("is_vehicle_visit"), None)

    def apply(d):
        fi = d.setdefault("user_friend_info", {})
        old = _fi_int(fi.get("is_vehicle_visit"), 0)
        if val is None:
            return "no-op（请求缺 is_vehicle_visit）"
        fi["is_vehicle_visit"] = str(val)
        return "is_vehicle_visit %s -> %s" % (old, val)

    note = state.mutate(apply, "Vehicle/setVisit 落账")
    state.log_note("Vehicle/setVisit -> %s" % note)
    print("[vehicle] setVisit %s" % note, flush=True)
    return []


@handler("Vehicle/unlockTechTree")
def vehicle_unlock_tech_tree(uid, req):
    """科技树节点解锁（RequestUnlockTechTreeNode::Request midx=110423）。

    契约：响应整段不读（SuccessJsonHandleData 无 get_text/无 CheckONE/
    无 JsonData/无字面量）→ 明文 ack []。请求体同样无键（Request 方法
    无 JsonWriter 调用，反汇编复核 0x2370b94）→ 具体节点只能宽容读取
    （vehicle_id/node_id/…，实抓后按真键校正；契约未证实）。
    落账口径：把目标车型的 L1 行 unlocked_nodes/skill_id 补成 5221 全表
    ——与 Vehicle/visit 的 _vehicle_unlocked_nodes（全解锁口径）一致。
    """
    vid = _fi_int(req.get("vehicle_id") or req.get("vid"), 0)
    node_ids = _vehicle_req_ids(req, "node_id_list", "node_ids", "node_id",
                                "ids", "tech_tree")

    def apply(d):
        rows = [r for r in _vehicle_vmap(d).values() if isinstance(r, dict)]
        row = None
        if vid:
            row = next((r for r in rows
                        if _fi_int(r.get("vehicle_id"), 0) == vid), None)
        if row is None and rows:
            row = rows[0]
        if row is None:
            return "no-vehicle"
        v = _fi_int(row.get("vehicle_id"), 0)
        if node_ids:
            have = [x for x in str(row.get("unlocked_nodes") or "").split(",")
                    if x.strip()]
            for n in node_ids:
                if str(n) not in have:
                    have.append(str(n))
            row["unlocked_nodes"] = ",".join(have)
        else:
            row["unlocked_nodes"] = _vehicle_unlocked_nodes(v)
        row["skill_id"] = _vehicle_skill_id(v)
        return "vehicle_id=%s nodes=%s" % (v, row["unlocked_nodes"])

    note = state.mutate(apply, "Vehicle/unlockTechTree 落账")
    state.log_note("Vehicle/unlockTechTree -> %s" % note)
    print("[vehicle] unlockTechTree %s" % note, flush=True)
    return []


@handler("Vehicle/fix")
def vehicle_fix(uid, req):
    """载具修复开始（RequestVehicleStartFix::Request midx=110474）。

    请求 {"if_quick": N, "fix_vehicle_list": [实例id,...]}（槽位
    0x7a3de38='if_quick' / 0x7a7d850='fix_vehicle_list'）。if_quick=1
    即快速修复（参照 Gun/fixGuns：立即修满，不额外扣券——客户端弹窗
    本地已扣，服务端再扣会双扣）。
    响应（'#'+gzip 信封，**JSON 数组**）：每行 SquadFixAction::.ctor 的
    无守卫键 id/squad_fix_slot/end_time 必须齐（见本节头注释）；空单回
    []（get_Count==0 → 客户端循环跳过，合法）。
    落账：写 vehicle_fix_act_info 槽位行 + 载具行 fix_end_time；快速
    修复直接 life 补满。成本不扣（fix_cost_vehicle/vehicle_repair_cost
    语义未证实，扣错重登回滚才弹错；客户端弹窗已按本地扣）。
    """
    if_quick = _fi_int(req.get("if_quick"), 0)
    ids = _vehicle_req_ids(req, "fix_vehicle_list", "vehicle_list",
                           "vehicle_with_user_ids", "vehicle_with_user_id")
    now = state.now()

    def apply(d):
        out = []
        for iid in ids:
            row = _vehicle_row_by_instance(d, iid)
            if row is None:
                continue
            full = _vehicle_full_life(row)
            slot = _vehicle_fix_slot_free(d)
            end = now if if_quick else now + _vehicle_fix_duration(
                row.get("life"), full)
            if if_quick:
                row["life"] = str(full)
            row["fix_end_time"] = str(end)
            if slot is not None:
                _vehicle_fix_rows(d).append({
                    "fix_slot": str(slot),
                    "vehicle_with_user_id": str(row.get("id")),
                    "end_time": str(end),
                })
            else:
                print("[vehicle] warn: no free fix slot for %s"
                      % row.get("id"), flush=True)
            out.append(_vehicle_fix_row_payload(row, slot or 1, end))
        return out

    out = state.mutate(apply, "Vehicle/fix quick=%s ids=%s"
                       % (if_quick, ids))
    print("[vehicle] fix quick=%s n=%d" % (if_quick, len(out)), flush=True)
    return out


@handler("Vehicle/fixFinish")
def vehicle_fix_finish(uid, req):
    """载具修复完工（RequestVehicleFinishFix::Request midx=110453）。

    请求 {"fix_slot_list": [槽位...], "if_quick": N}（槽位
    0x7b40f08='fix_slot_list' / 0x7a3de38='if_quick'）。响应只认明文
    '1'/'[]'（SuccessHandleData = get_text → CheckONE，不读 JSON）→
    明文 ack []（PLAIN_ACK_ROUTES 已登记）。
    落账（参照 Gun/fixFinish）：按槽位取 vehicle_fix_act_info 行 → 载具
    life 补满 + fix_end_time=now + 摘 act 行；槽位行缺失时按
    fix_end_time 升序兜底（同 _complete_fix 口径）。
    """
    slots = _vehicle_req_ids(req, "fix_slot_list", "fix_slot")
    now = state.now()

    def apply(d):
        finished = []
        rows = _vehicle_fix_rows(d)
        for slot in (slots or [1]):
            hit = None
            for r in rows:
                if _fi_int(r.get("fix_slot"), 0) == slot:
                    hit = r
                    break
            if hit is None:              # 行缺失：按到期时刻升序兜底
                pending = []
                for r in rows:
                    try:
                        pending.append((int(r.get("end_time") or 0), r))
                    except (TypeError, ValueError):
                        continue
                pending.sort(key=lambda t: t[0])
                hit = pending[0][1] if pending else None
            if hit is None:
                continue
            row = _vehicle_row_by_instance(d, hit.get("vehicle_with_user_id"))
            rows.remove(hit)
            if row is not None:
                row["life"] = str(_vehicle_full_life(row))
                row["fix_end_time"] = str(now)
                finished.append(str(row.get("id")))
        return "slots=%s finished=%s" % (slots, finished)

    note = state.mutate(apply, "Vehicle/fixFinish %s" % (slots or [1]))
    state.log_note("Vehicle/fixFinish -> %s" % note)
    print("[vehicle] fixFinish %s" % note, flush=True)
    return []


@handler("Vehicle/maintain")
def vehicle_maintain(uid, req):
    """车间维护（RequestVehicleMaintain::Request midx=110456）。

    请求 {"to_user_id": N}（槽位 0x79d3d50='to_user_id'，单键）。
    响应（'#'+gzip 信封）：{"visit_message": <int>}——SuccessJsonHandleData
    Contains('visit_message') → get_Item → get_Int，之后读
    vehicle_maintainance 配置串本地算展示文案（契约同证），服务端无需
    回其余键。visit_message 取值 = game_config vehicle_visitmessage 的
    首个文案 id（本档 31965；取值语义契约未证实，回 0 会让文案下标
    落空，取配置首键是最小合理口径）。
    落账：vehicle_maintain_info（本地移植留档键）{to_user_id: {num,last_time}}。
    """
    fuid = _fi_int(req.get("to_user_id") or req.get("toUserId")
                   or req.get("f_userid") or req.get("user_id"), 0)
    msg = 0
    first = _game_config_str("vehicle_visitmessage", "").split(";")
    if first and ":" in first[0]:
        msg = _fi_int(first[0].split(":")[0], 0)

    def apply(d):
        info = d.setdefault("vehicle_maintain_info", {})
        if not isinstance(info, dict):
            info = d["vehicle_maintain_info"] = {}
        key = str(fuid or _self_friend_uid(d))
        cur = info.get(key) if isinstance(info.get(key), dict) else {}
        cur["num"] = _fi_int(cur.get("num"), 0) + 1
        cur["last_time"] = state.now()
        info[key] = cur
        return "to=%s num=%s" % (key, cur["num"])

    note = state.mutate(apply, "Vehicle/maintain to_user_id=%s" % fuid)
    state.log_note("Vehicle/maintain -> %s" % note)
    print("[vehicle] maintain %s" % note, flush=True)
    return {"visit_message": msg}


@handler("Vehicle/unlock")
def vehicle_unlock(uid, req):
    """解锁新载具（RequestVehicleUnlock::Request midx=110479）。

    请求 {"vehicle_id": N}（槽位 0x7a52628='vehicle_id'，单键）。
    响应（'#'+gzip 信封）：{"vehicle_info": <单个载具行>}——Contains
    守卫命中后 get_Item('vehicle_info') → new Vehicle::.ctor(json) →
    写回 GameData 静态字段（契约同证），行形状复用 _vehicle_row +
    5224 同盟模板补六个 String 子结构（同 _vehicle_friend_info 口径）。
    落账：vehicle_with_user_info 追加新实例行（实例 id = 现有最大 + 1）；
    已解锁（该车型已有实例）不重复建行，回现有行（幂等）。
    """
    vid = _fi_int(req.get("vehicle_id") or req.get("vid"), 0)
    if vid <= 0:
        # 不带 vehicle_info 键：Contains 守卫不成立客户端整段跳过（带空对象
        # 会让 Vehicle::.ctor 对空行跑解析，Vehicle/visit r25 有同类实证）。
        return {}

    def apply(d):
        owned = [r for r in _vehicle_vmap(d).values()
                 if isinstance(r, dict)
                 and _fi_int(r.get("vehicle_id"), 0) == vid]
        if owned:
            return {"row": owned[0], "created": False}
        fuid = _self_friend_uid(d)
        row = _vehicle_row(fuid, vid)
        row["id"] = _vehicle_next_instance_id(d)
        tpl = _vehicle_ally_template(vid) or {}
        row["locked_slots"] = str(tpl.get("locked_slots") or "")
        row["unlocked_nodes"] = (str(tpl.get("unlocked_nodes") or "")
                                 or _vehicle_unlocked_nodes(vid))
        row["skill_id"] = _vehicle_skill_id(vid)
        row["component"] = str(tpl.get("component") or "")
        row["common_component"] = str(tpl.get("common_component") or "")
        row["crew"] = str(tpl.get("crew") or "")
        row["skin"] = _fi_int(tpl.get("skin"), row.get("skin", 0))
        d.setdefault("vehicle_with_user_info", {})[row["id"]] = row
        return {"row": row, "created": True}

    res = state.mutate(apply, "Vehicle/unlock vehicle_id=%s" % vid)
    row = res.get("row") or {}
    print("[vehicle] unlock vehicle_id=%s instance=%s created=%s"
          % (vid, row.get("id"), res.get("created")), flush=True)
    return {"vehicle_info": row}


@handler("Vehicle/changeComponentLock")
def vehicle_change_component_lock(uid, req):
    """部件锁定/解锁（CommonVehicleComponentListController::RequestLock
    midx=60115 直发，请求体 lock/unlock 两个数组，契约已证）。

    响应只认明文 '1'/'[]'（RequestLockHandle = get_text → CheckONE，
    不读 JSON）→ 明文 ack []（PLAIN_ACK_ROUTES 已登记）。
    落账：vehicle_component_with_user_info 对应行 is_locked 置 1/0。
    """
    lock_ids = _vehicle_req_ids(req, "lock")
    unlock_ids = _vehicle_req_ids(req, "unlock")

    def apply(d):
        rows = d.get("vehicle_component_with_user_info") or {}
        if not isinstance(rows, dict):
            rows = d["vehicle_component_with_user_info"] = {}
        done = []
        for iid, flag in ([(i, 1) for i in lock_ids]
                          + [(i, 0) for i in unlock_ids]):
            row = rows.get(str(iid))
            if not isinstance(row, dict):
                continue
            row["is_locked"] = str(flag)
            done.append("%s=%s" % (iid, flag))
        return done

    done = state.mutate(apply, "Vehicle/changeComponentLock lock=%s unlock=%s"
                        % (lock_ids, unlock_ids))
    state.log_note("Vehicle/changeComponentLock -> %s" % (done or []))
    print("[vehicle] changeComponentLock lock=%s unlock=%s done=%s"
          % (lock_ids, unlock_ids, done), flush=True)
    return []


@handler("Vehicle/disassembleComponent")
def vehicle_disassemble_component(uid, req):
    """部件拆解（RequestRetireComponents::Request midx=110014，请求体
    component_list 数组，契约已证）。

    响应只认明文 '1'/'[]'（SuccessHandleData = get_text → CheckONE，
    不读 JSON）→ 明文 ack []。客户端本地按 GetComponentRetireMaterial ×
    vehicle_component_strengthen_ratio 算返还并 AddItem（契约同证），
    服务端必须镜像入账否则重登回滚。GetComponentRetireMaterial 方法体
    磁盘密文无法定表（0x21e11a0 反汇编无输出），按最小合理口径（契约
    未证实）：返还 = 组件累计 exp ÷ 100（game_config
    vehicle_component_exp_item 的 item60 兑率）× strengthen_ratio，
    折成「组件加工包」item 60 入账。
    落账：组件行移除 + 部件串引用清洗（vehicle 行 component/
    common_component 里的该实例 id 摘掉）。
    """
    ids = _vehicle_req_ids(req, "component_list", "component_ids")
    ratio = _game_config_float("vehicle_component_strengthen_ratio", 0.8)

    def apply(d):
        rows = d.get("vehicle_component_with_user_info") or {}
        if not isinstance(rows, dict):
            rows = d["vehicle_component_with_user_info"] = {}
        total_exp = 0
        removed = []
        for iid in ids:
            row = rows.get(str(iid))
            if not isinstance(row, dict):
                continue
            if _fi_int(row.get("is_locked"), 0):
                state.log_note("Vehicle/disassembleComponent 跳过锁定 %s"
                               % iid)
                continue
            total_exp += _fi_int(row.get("exp"), 0)
            rows.pop(str(iid), None)
            removed.append(iid)
        gone = {str(i) for i in removed}
        for row in _vehicle_vmap(d).values():
            if not isinstance(row, dict):
                continue
            for key in ("component", "common_component"):
                parts = [p for p in str(row.get(key) or "").split(",")
                         if p.strip()]
                keep = [p for p in parts if p.partition(":")[2] not in gone]
                if keep != parts:
                    row[key] = ",".join(keep)
        packs = int(total_exp / 100.0 * ratio) if total_exp > 0 else 0
        if packs > 0:
            state.add_item(d, 60, packs)
        return "removed=%s exp=%d packs=%d" % (removed, total_exp, packs)

    note = state.mutate(apply, "Vehicle/disassembleComponent %s" % ids)
    state.log_note("Vehicle/disassembleComponent -> %s" % note)
    print("[vehicle] disassembleComponent %s" % note, flush=True)
    return []


# ================================================================ B1 装备/誓约/扩编/送礼（2026-10-11）
# 端点真名来自 metadata 字面量枚举 + requests.log 实抓：
#   Equip/gunEquip     {if_outfit, gun_with_user_id, equip_with_user_id, equip_slot}
#                      单件装/卸（if_outfit=0 卸下）
#   Equip/unequip      {equip_with_user_ids:[equip 实例 id]}   批量卸下（装备面板
#                      「全部卸下」）。2026-10-12 反汇编定案：字面量 Equip/unequip
#                      （litgrep idx 29019）对应 RequestEquipUnequip（metadata 行
#                      95756-95758，方法体磁盘加密，从内存段 tools/_seg_5.bin 反汇编）：
#                      Request(0x2b12748) 只写一个属性 equip_with_user_ids；
#                      SuccessHandleData(0x2b12b8c) 走 WWW::get_text → CheckONE
#                      （0x2b12c4c），故须回明文 []。
#   Gun/contract       {gun_with_user_id}                     誓约：好感满格后 soul_bond 0→1
#   Gun/combineGun     {gun_with_user_id, combine:[gun_with_user_id]}  扩编：吃同名枪 +1 编制位
#                      （**combine 元素是实例 id，不是 gun_id**：客户端
#                      CombineController::RequestCombine 写的是 arrItem[i].gun.<+0x18>
#                      = Gun.id（long），与服务端按 id 匹配一致，2026-10-12 复核）
#   Dorm/giftToGun     {item_id, gun_with_user_id, num, new}
#   Dorm/giftToSangvis {user_id, item_id, sangvis_with_user_id, num}
# 送礼 favor 增值 = 5087（StcGift_item）favor 列 × num。Equip 族其余端点
# （retire/eatEquip/adjust/developLog…）仍未实抓；Equip/preset、Equip/presetList
# 已实抓并实现（见文件末尾「预设与纪录」节，2026-10-24）。

GUN_LINK_MAX = 5             # 扩编编制位上限


def _equip_slot_clear(d, equip_key, except_gun_key=None):
    """把「任何枪的 equipN 指向 equip_key」的槽位清 0（except_gun_key 除外）。

    健壮性用（2026-10-12）：换装/卸下时若装备已被别的枪占用（越权或参数不符），
    不清旧枪槽位会留孤儿绑定（枪 A 槽位指向已归枪 B 的装备）。真实客户端不会发
    这种请求（实抓 4 次都带匹配 id），这里只做兜底。"""
    for g in d.get("gun_with_user_info") or []:
        if except_gun_key is not None and str(g.get("id")) == str(except_gun_key):
            continue
        for i in range(1, 5):
            if str(g.get("equip%d" % i) or "0") == str(equip_key):
                g["equip%d" % i] = "0"


def _equip_row(d, equip_key):
    """equip_with_user_info 行（dict 键 = 装备实例 id）。"""
    equips = d.get("equip_with_user_info") or {}
    if not isinstance(equips, dict):
        return None
    return equips.get(str(equip_key))


def _equip_unbind(d, equip_key, gun_key):
    """装备行解绑：gun_with_user_id 归 0（仅当它确实绑在 gun_key 上）。返回行。"""
    row = _equip_row(d, equip_key)
    if row is None:
        return None
    if str(row.get("gun_with_user_id") or "0") == str(gun_key):
        row["gun_with_user_id"] = "0"
    return row


def _gift_row_vals(item_id):
    """5087（StcGift_item）行的 **(favor 列, exp 列)** = (下标 4, 下标 13)。

    字段序（clsfields --exact Cmd.StcGift_item，与 tables2/_columns.json 一致）：
    id,name,type,rank,**favor(4)**,fit_gun,skin,poster,code,normal_description,
    bonus_description,description,is_hidden,**exp(13)**,… —— 两列并不相邻。
    实例：400001 = [400001,'gift_item-10400001',4,6,**0**,0,0,0,
    'SangvisExp_RapidGrowthDisk',…,0,**3000**,0,'19,20,22',…] → favor=0、exp=3000/个。

    返回 None = **表里没有这件礼物**（调用方应拒绝：不要白送、也不要扣货）；
    表读不出来也回 None。favor/exp 列缺失或非数字按 0 处理（合法口径）。
    """
    try:
        table = stc("5087")
    except (OSError, ValueError):
        return None
    rows = table.get("rows") if isinstance(table, dict) else table
    for r in rows or []:
        if r and str(r[0]) == str(item_id):
            try:
                favor = int(r[4] or 0)
            except (TypeError, ValueError):
                favor = 0
            try:
                exp = int(r[13] or 0)
            except (IndexError, TypeError, ValueError):
                exp = 0
            return favor, exp
    return None


def _gift_favor(item_id):
    """5087 favor 列（第 5 列）。

    返回 None = **表里没有这件礼物**（调用方应拒绝：不要白送、也不要扣货）；
    返回 0 = 表里有这行但 favor 列是 0（合法口径，照常吃礼物）；表读不出来也回 None。"""
    vals = _gift_row_vals(item_id)
    return None if vals is None else vals[0]


def _gift_row_type(item_id):
    """5087 第3列（下标2）的礼物种类；查不到回 0。type3=枪用经验道具，type4=铁血经验磁盘。"""
    try:
        table = stc("5087")
    except (OSError, ValueError):
        return 0
    rows = table.get("rows") if isinstance(table, dict) else table
    for r in rows or []:
        if r and str(r[0]) == str(item_id):
            try:
                return int(r[2] or 0)
            except (IndexError, TypeError, ValueError):
                return 0
    return 0


def _gift_skin(item_id):
    """5087 skin 列（第 7 列，下标 6）= 该礼物解锁的皮肤 id；无/非法回 0。

    5087 列序：id,name,type,rank,favor,fit_gun,**skin(6)**,poster,code,…
    例：id 1 → skin 1（5048 id 1）；302 → skin 302。客户端
    RequestSendGift::SuccessJsonHandleData(0x2629434) 在送礼成功后读
    this+0x40→+0x18→+0x30（= 5087.skin）决定解锁/补偿；服务端必须持久化
    同一结果（INDEX_SKIN_CONTRACT §7.3）。
    """
    try:
        table = stc("5087")
    except (OSError, ValueError):
        return 0
    rows = table.get("rows") if isinstance(table, dict) else table
    for r in rows or []:
        if r and str(r[0]) == str(item_id):
            try:
                return int(r[6] or 0)
            except (IndexError, TypeError, ValueError):
                return 0
    return 0


def _gift_poster_furniture(item_id):
    """5087 poster 列（第 8 列，下标 7）= 该礼物绑定的海报**家具 id**，
    且必须是 5015 家具表里存在的 id；不满足回 0。

    数据实证：5087 全部 890 个 skin>0 行里 876 行的 poster 落在 5015
    （如 id 1 → 30001 'poster_pm_halloween'，classes=300 海报类）；
    仅礼物 201-214（皮肤 201-214）这 14 行 poster=0。
    客户端 RequestSendGift.SuccessJsonHandleData 用响应里的 furniture_id
    建 Furniture 并 Furniture::get_info（0x26297cc），0 会 NRE（见
    Dorm/skinToGun 注释），所以 poster 无效时调用方要退回玩家已有家具。
    """
    try:
        table = stc("5087")
    except (OSError, ValueError):
        return 0
    rows = table.get("rows") if isinstance(table, dict) else table
    poster = 0
    for r in rows or []:
        if r and str(r[0]) == str(item_id):
            try:
                poster = int(r[7] or 0)
            except (IndexError, TypeError, ValueError):
                poster = 0
            break
    if poster <= 0:
        return 0
    try:
        if poster in {int(f["id"]) for f in _furniture_rows()}:
            return poster
    except (OSError, ValueError, KeyError):
        return 0
    return 0


def _gift_consume(d, item_id, num):
    """礼物库存扣减；库存不足/无该行/无 gift_with_user_info 键 → False 且**不改动**
    （不 setdefault、不写负数）。gift_with_user_info 行 {item_id, number}，实测
    2026-10-11：蛋奶草莓芝士 100003 在这里，不在 item_with_user_info。"""
    gifts = d.get("gift_with_user_info")
    if not isinstance(gifts, list):
        return False
    for r in gifts:
        if not isinstance(r, dict) or str(r.get("item_id")) != str(item_id):
            continue
        try:
            have = int(r.get("number") or 0)
            want = int(num)
        except (TypeError, ValueError):
            return False
        if have < want:
            return False
        r["number"] = str(have - want)
        return True
    return False


def _favor_add(row, add):
    """favor 上限只看 favor_toplimit（誓约后翻倍到 2000000；max_favor 是
    誓约前口径，实测 2026-10-11：max_favor=1000000 时客户端已按 /200 显示）。"""
    try:
        cap = int(row.get("favor_toplimit") or 0)
    except (TypeError, ValueError):
        cap = 0
    if cap <= 0:
        cap = 10 ** 9
    row["favor"] = str(min(cap, int(row.get("favor") or 0) + add))


@handler("Equip/gunEquip")
def equip_gun_equip(uid, req):
    """装/卸装备。equip_with_user_id=0 → 卸下该槽位；换装时旧装备回仓库。"""
    gun_key = str(req.get("gun_with_user_id") or "")
    equip_key = str(req.get("equip_with_user_id") or "0")
    try:
        slot = int(req.get("equip_slot") or req.get("slot") or 1)
    except (TypeError, ValueError):
        slot = 1
    slot = min(4, max(1, slot))

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            return None
        equips = d.setdefault("equip_with_user_info", {})
        if not isinstance(equips, dict):
            equips = d["equip_with_user_info"] = {}
        field = "equip%d" % slot
        old = str(gun.get(field) or "0")
        if not int(req.get("if_outfit") or 0):
            # if_outfit=0 = 卸下（实抓 2026-10-11：同端点同 equip id，仅标志不同）
            gun[field] = "0"
            # 双向清理：槽位里的旧装备 + 请求点名的装备都解绑（参数不符时不留孤儿）
            for key in {old, equip_key}:
                if key not in ("", "0"):
                    _equip_unbind(d, key, gun_key)
            return gun
        if old not in ("", "0") and old != equip_key:
            old_row = equips.get(old)
            if old_row is not None:
                old_row["gun_with_user_id"] = "0"
        if equip_key in ("", "0"):
            gun[field] = "0"
        else:
            row = equips.get(equip_key)
            if row is None:
                return None
            # 该装备若已被别的枪占用：先清旧枪槽位（不留孤儿绑定）
            _equip_slot_clear(d, equip_key, except_gun_key=gun_key)
            row["gun_with_user_id"] = gun_key
            gun[field] = equip_key
        return gun

    out = state.mutate(apply, "Equip/gunEquip gun=%s equip=%s slot=%d if_outfit=%s"
                       % (gun_key, equip_key, slot, req.get("if_outfit")))
    if out is None:
        # 静默成功最容易掩盖问题（客户端本地显示已装好、服务端无记录，重登回退）；
        # 响应必须保持明文 []（CheckONE），所以只在变更日志留痕便于排查。
        state.log_note("Equip/gunEquip 无匹配 gun=%s equip=%s slot=%d if_outfit=%s"
                       % (gun_key, equip_key, slot, req.get("if_outfit")))
    # 明文 ack 口径（PLAIN_ACK_ROUTES）：客户端本地自结装备变更，
    # SuccessHandleData 先 CheckONE（== "[]"），回对象会弹「程序运行错误」
    # （2026-10-11 实机实证；RequestEquipUnequip::SuccessHandleData 反汇编同构）。
    return []


@handler("Equip/unequip")
def equip_unequip(uid, req):
    """批量卸下（装备面板「全部卸下」，2026-10-12 补）。

    请求 = {equip_with_user_ids:[装备实例 id,...]}（反汇编
    RequestEquipUnequip::Request 0x2b12748 实测：只序列化这一个属性，
    逐个写 EquipInfo 列表里的装备 id；isExceptExclusiveEquip 只是本地过滤
    开关，不进 JSON）。响应 = 明文 []（SuccessHandleData 0x2b12b8c 先
    CheckONE 0x2b12c4c，且本地结算只用请求对象自身字段）。

    本地移植口径：逐件解绑 —— equip 行 gun_with_user_id=0，并按该行反查枪槽位
    清 0（不影响其它装备）。找不到的 id 跳过，全部找不到时在变更日志留痕。"""
    raw = req.get("equip_with_user_ids") or []
    if not isinstance(raw, list):
        raw = []
    keys = [str(i) for i in raw if str(i) not in ("", "0")]

    def apply(d):
        done = 0
        for key in keys:
            row = _equip_row(d, key)
            if row is None:
                continue
            # 批量卸下：装备侧直接解绑，再把所有指向它的枪槽位清 0
            row["gun_with_user_id"] = "0"
            _equip_slot_clear(d, key)
            done += 1
        return done

    done = state.mutate(apply, "Equip/unequip n=%d ids=%s"
                        % (len(keys), keys[:8]))
    if not done:
        state.log_note("Equip/unequip 无匹配装备 ids=%s keys=%s"
                       % (keys[:8], sorted(req)[:8]))
    return []


# ---------------------------------------------------------------- 装备强化（Equip/eatEquip）
# 实抓（logs/mission_bodies.log:12319-12332，2026-10-15 10:44:10-11，同一 UI 点击
# 被客户端重发 5 条同体 71B；requests.log:138828-138842 -> 200 [未注册兜底]
# resp=113B = '#'+gzip 兜底对象 → 客户端弹「程序运行错误」并重发）：
#   {"equip_with_user_id":123830503,"cost_item50_num":0,"food":[124243057]}
# 反汇编（sender = ResearchEquipmentStrengthenController::RequestLevelUpEquipment，
# `GF_META=memfix python tools/lit_slot.py --scan 97287` 输出 0x03997360/0x039973c4/
# 0x039973f4 三个 WritePropertyName，与实抓键序逐字一致）：food 是数组，元素 =
# 被吃掉的装备**实例 id**，元素个数被 `Mathf::Min(count, 0x28)` 截到 40。
# 请求体里没有 mp/ammo/mre/part —— 强化资源成本是客户端本地算并本地扣、不上行。
#
# 响应（handler = ResearchEquipmentStrengthenController::RequestRetireEquipmentHandle，
# meta 97288 / VA 0x39976e8）：**'#'+gzip 的普通 JSON 信封**（不要进
# PLAIN_ACK_ROUTES），根对象两个 int 键，各被 JsonData::Contains 包住（缺键不抛，
# 但类型必须是 int）：
#   · cost_item50_num —— 0x39977a4 Contains → get_Int → 客户端
#     UserInfo.set_equipCapsule(get_equipCapsule() - v)；get_equipCapsule 内
#     `mov w0,#0x32`（VA 0x377f06c）= **item 50**（L1 实测 item 50 = 9534 行）。
#   · equip_add_exp —— 0x3997930 Contains → get_Int → 客户端把目标装备 level 加上
#     GetLevelToBeAdded(v)（0x399796c-0x3997a18）。
# keyscan 97288 另外报的 'ShowLight'/'AfterStrengthenClear' 是误报（VA 0x3997f58/
# 0x3997f74 处是 MonoBehaviour::Invoke(string,float) 的 UI 动画名实参）。
EQUIP_CAPSULE_ITEM = 50          # 客户端 UserInfo.equipCapsule 的镜像道具（0x32）
EQUIP_STRENGTHEN_FOOD_MAX = 40   # Mathf::Min(count, 0x28)
EQUIP_LV_LIMIT_DEFAULT = 10      # game_config equip_lv_limit
# 契约 rules③ 的系数默认值（game_config_info 缺表/缺键时用契约给的值）
BASIC_EQUIP_EXP_DEFAULT = {2: 50.0, 3: 100.0, 4: 175.0, 5: 300.0}
EQUIP_EXP_RATE_DEFAULT = {2: 0.8, 3: 1.0, 4: 2.0, 5: 4.0}
SAME_EQUIP_EXP_RATE_DEFAULT = 3.0
EQUIP_STRENGTHEN_RATIO_DEFAULT = 0.8
EQUIP_INTENSIVE_EXP_DEFAULT = 100.0
# 装备强化的四资源成本（客户端 GetResourceCost 0x3994f74）：
#   base = max(0, min(total_add, ceil(equip_exp_rate[target.rank] * K
#                                      * equip_lv_limit - 目标当前 equip_exp)))
#   cost = ceil(5038.powerup_* × base)
# K 对应客户端 GameData+0x220 的集合（字段名未定位）→ GF_EQUIP_COST_K
# （默认 100，**数值未定案**）。EQUIP_POWERUP_COST_BASE 是旧实现的固定
# 基准，第二轮起不再参与计算，保留常量仅为对照。
EQUIP_POWERUP_COST_BASE = 100.0
EQUIP_POWERUP_COLS = (("mp", 38), ("ammo", 39), ("mre", 40), ("part", 41))


def _game_config_float(name, default):
    """game_config 单个浮点参数（坏值回 default）。"""
    try:
        return float(_game_config_str(name) or default)
    except (TypeError, ValueError):
        return default


def _game_config_star_floats(name, default):
    """game_config "2:50,3:100" → {2: 50.0, 3: 100.0}（坏值/空 → default）。"""
    out = {}
    for part in _game_config_str(name).split(","):
        kv = part.strip().split(":")
        if len(kv) != 2:
            continue
        try:
            out[int(kv[0])] = float(kv[1])
        except ValueError:
            continue
    return out or dict(default)


# 5038（StcEquip）不在盘时的**回退表**：equip_id → 星级（列 3）。
# 数据来源 = data/cdn/stc_package.zip 内 5038.stc（已解析副本 gfport/port/out/stc/
# tables2/5038.json，496 行 × 54 列；两处逐行一致）。表一旦落盘，stc("5038")
# 自动接管，本表仅兜底。
# 星级分布：5★427 / 4★28 / 3★23 / 2★18。
_EQUIP_RANK_FALLBACK = {
    1: 2, 2: 3, 3: 4, 4: 5, 5: 2, 6: 3, 7: 4, 8: 5, 9: 2, 10: 3, 11: 4, 12: 5,
    13: 2, 14: 3, 15: 4, 16: 5, 17: 2, 18: 3, 19: 4, 20: 5, 21: 2, 22: 3, 23: 4, 24: 5,
    25: 2, 26: 3, 27: 4, 28: 5, 29: 2, 30: 3, 31: 4, 32: 5, 33: 2, 34: 3, 35: 4, 36: 5,
    37: 2, 38: 3, 39: 4, 40: 5, 42: 3, 43: 4, 44: 5, 45: 2, 46: 3, 47: 4, 48: 5, 49: 5,
    50: 5, 51: 2, 52: 3, 53: 4, 54: 5, 55: 2, 56: 3, 57: 4, 58: 5, 59: 5, 60: 5, 61: 5,
    62: 5, 63: 2, 64: 3, 65: 4, 66: 5, 67: 4, 68: 5, 69: 2, 70: 3, 71: 4, 72: 5, 73: 2,
    74: 3, 75: 4, 76: 5, 77: 2, 78: 3, 79: 4, 80: 5, 81: 5, 82: 5, 83: 5, 84: 5, 85: 5,
    86: 5, 87: 2, 88: 3, 89: 4, 90: 5, 91: 5, 92: 5, 93: 5, 94: 5, 95: 5, 96: 5, 97: 5,
    98: 5, 99: 5, 100: 5, 101: 5, 102: 5, 103: 5, 104: 5, 105: 5, 106: 5, 107: 5, 108: 5, 109: 5,
    110: 5, 111: 5, 112: 5, 113: 5, 114: 5, 115: 5, 117: 5, 118: 5, 119: 5, 120: 5, 121: 5, 122: 5,
    123: 5, 124: 5, 125: 5, 126: 5, 127: 5, 128: 5, 129: 5, 130: 5, 131: 5, 132: 5, 133: 5, 134: 5,
    135: 5, 136: 5, 137: 5, 138: 5, 139: 5, 140: 5, 141: 5, 142: 5, 143: 5, 144: 5, 145: 5, 146: 5,
    147: 5, 148: 5, 149: 5, 150: 5, 151: 5, 152: 5, 153: 5, 154: 5, 155: 5, 156: 5, 157: 5, 158: 5,
    159: 5, 160: 5, 161: 5, 162: 5, 163: 5, 164: 5, 165: 5, 166: 5, 167: 5, 168: 5, 169: 5, 170: 5,
    171: 5, 172: 5, 173: 5, 174: 5, 175: 5, 176: 5, 177: 5, 178: 5, 179: 5, 180: 5, 181: 5, 182: 5,
    183: 5, 184: 5, 185: 5, 186: 5, 187: 5, 188: 5, 189: 5, 190: 5, 191: 5, 192: 5, 193: 5, 194: 5,
    195: 5, 196: 5, 197: 5, 198: 5, 199: 5, 200: 5, 201: 5, 202: 5, 203: 5, 204: 5, 205: 5, 206: 5,
    207: 5, 208: 5, 209: 5, 210: 5, 211: 5, 212: 5, 213: 5, 214: 5, 215: 5, 216: 5, 217: 5, 218: 5,
    219: 5, 220: 5, 221: 5, 222: 3, 223: 4, 224: 5, 225: 5, 226: 4, 227: 5, 228: 4, 229: 5, 230: 4,
    231: 5, 232: 3, 233: 4, 234: 5, 235: 5, 236: 5, 237: 5, 238: 5, 239: 5, 240: 5, 241: 5, 242: 5,
    243: 5, 244: 5, 245: 5, 246: 5, 247: 5, 248: 5, 249: 5, 250: 5, 251: 5, 252: 5, 253: 5, 254: 5,
    255: 5, 256: 5, 257: 5, 258: 5, 259: 5, 260: 5, 261: 5, 262: 5, 263: 5, 264: 5, 265: 5, 266: 5,
    267: 5, 268: 5, 269: 5, 270: 5, 271: 5, 272: 5, 273: 5, 274: 5, 275: 5, 276: 5, 277: 5, 278: 5,
    279: 5, 280: 5, 281: 5, 282: 5, 283: 5, 284: 5, 285: 5, 286: 5, 287: 5, 288: 5, 289: 5, 290: 5,
    291: 5, 292: 5, 293: 5, 294: 5, 295: 5, 296: 5, 297: 5, 298: 5, 299: 5, 300: 5, 301: 5, 302: 5,
    303: 5, 304: 5, 305: 5, 306: 3, 307: 4, 308: 5, 309: 5, 310: 4, 311: 5, 312: 3, 313: 4, 314: 5,
    315: 5, 316: 5, 317: 5, 318: 5, 319: 5, 320: 5, 321: 5, 322: 5, 323: 5, 324: 5, 325: 5, 326: 5,
    327: 5, 328: 5, 329: 5, 330: 5, 331: 5, 332: 5, 333: 5, 334: 5, 335: 5, 336: 5, 337: 5, 338: 5,
    339: 5, 340: 5, 341: 5, 342: 5, 343: 5, 344: 5, 345: 5, 346: 5, 347: 5, 348: 5, 349: 5, 350: 5,
    351: 5, 352: 5, 353: 5, 354: 5, 355: 5, 356: 5, 357: 5, 358: 5, 359: 5, 360: 5, 361: 5, 362: 5,
    363: 5, 364: 5, 365: 5, 366: 5, 367: 5, 368: 5, 369: 5, 370: 5, 371: 5, 372: 5, 373: 5, 374: 5,
    375: 5, 376: 5, 377: 5, 378: 5, 379: 5, 380: 5, 381: 5, 382: 5, 383: 5, 384: 5, 385: 5, 386: 5,
    387: 5, 388: 5, 389: 5, 390: 5, 391: 5, 392: 5, 393: 5, 394: 5, 395: 5, 396: 5, 397: 5, 398: 5,
    399: 5, 400: 5, 401: 5, 402: 5, 403: 5, 404: 5, 405: 5, 406: 5, 407: 5, 408: 5, 409: 5, 410: 5,
    411: 5, 412: 5, 413: 5, 414: 5, 415: 5, 416: 5, 417: 5, 418: 5, 419: 5, 420: 5, 421: 5, 422: 5,
    423: 5, 424: 5, 425: 5, 426: 5, 427: 5, 428: 5, 429: 5, 430: 5, 431: 5, 432: 5, 433: 5, 434: 5,
    435: 5, 436: 5, 437: 5, 438: 5, 439: 5, 440: 5, 441: 5, 442: 5, 443: 5, 444: 5, 445: 5, 446: 5,
    447: 5, 448: 5, 449: 5, 450: 5, 451: 5, 452: 5, 453: 5, 454: 5, 455: 5, 456: 5, 457: 5, 458: 5,
    459: 5, 460: 5, 461: 5, 462: 5, 463: 5, 464: 5, 465: 5, 466: 5, 467: 5, 468: 5, 469: 5, 470: 5,
    471: 5, 472: 5, 473: 5, 474: 5, 475: 5, 476: 5, 477: 5, 478: 5, 479: 5, 480: 5, 481: 5, 482: 5,
    483: 5, 484: 5, 485: 5, 486: 5, 487: 5, 488: 5, 489: 5, 490: 5, 491: 5, 492: 5, 493: 5, 494: 5,
    495: 5, 496: 5, 497: 5, 498: 5,
}
def _equip_rank_of(equip_id):
    """装备星级 = 5038（equip 表）第 3 列 rank。查不到 → 0。

    server/data/stc/5038.json 不在盘时（真源 data/cdn/stc_package.zip，已解析副本
    gfport/port/out/stc/tables2/5038.json，nrows=496 ncols=54）改用模块级
    _EQUIP_RANK_FALLBACK（同表逐行拷入的 496 项）。——旧行为是表不在盘就恒回 0，
    导致 Equip/eatEquip 对**带 food 的整单拒绝**（2026-10-16 直连复验失败项：
    实抓体 add_exp 恒 0）；表一旦落盘 stc() 自动接管。
    """
    try:
        rows = stc("5038")
    except OSError:
        try:
            return int(_EQUIP_RANK_FALLBACK.get(int(equip_id), 0))
        except (TypeError, ValueError):
            return 0
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    for r in rows:
        try:
            if str(r[0]) == str(equip_id):
                return int(r[3] or 0)
        except (IndexError, TypeError, ValueError):
            continue
    return 0


def _equip_level_of(exp, limit=EQUIP_LV_LIMIT_DEFAULT):
    """装备经验 → 等级：equip_exp_info 的 level→累计 exp 阈值（50,110,…,2500），
    取「阈值 ≤ exp」的最高级，按 equip_lv_limit 封顶。

    口径核对：L1 实测 559 行里 537 行的 (equip_exp, equip_level) 与本式一致
    （含样本 48153962 exp=10000 → lv 10）；余 22 行等级低于本式结果，多为
    is_locked=1 且带校准历史（adjust_count/last_adjust）的行，按曲线属脏数据。
    """
    lv = 0
    for r in _stc_objs("equip_exp_info"):
        try:
            if int(exp) >= int(r.get("exp") or 0):
                lv = max(lv, int(r.get("level") or 0))
        except (TypeError, ValueError):
            continue
    return min(lv, int(limit or EQUIP_LV_LIMIT_DEFAULT))


def _equip_powerup_cost(target, foods, total_add):
    """本次强化的四资源成本 → {mp/ammo/mre/part: 数量}。

    客户端 ResearchEquipmentStrengthenController::GetResourceCost
    （VA 0x3994f74）：
        base = max(0, min(total_add,
                   ceil(GetEquipLevelUpRate(target.rank) * K
                        * EquipInfo[+0x118] - EquipInfo[+0x8c])))
        cost = ceil(powerup_rate * base)
    · GetEquipLevelUpRate = game_config equip_exp_rate（2:0.8/3:1/4:2/5:4）；
    · powerup_rate = 5038 的 powerup_mp/ammo/mre/part（列 38..41，**目标装备**
      的行；行 2 = 0.45/0.15/0.30/0.15）；
    · K = GF_EQUIP_COST_K（默认 100，**数值未定案**）；EquipInfo[+0x118] 暂用
      equip_lv_limit（=10），EquipInfo[+0x8c] 暂用目标当前 equip_exp
      —— 这两个字段名未定位，整段标 inferred。
    foods 参数保留用于旧调用口径核对，当前不参与计算。
    """
    spec = _equip_5038_row(str((target or {}).get("equip_id") or ""))
    if spec is None:
        return {}
    try:
        rank = int(_equip_rank_of((target or {}).get("equip_id")))
    except (TypeError, ValueError):
        rank = 0
    rates = _game_config_star_floats("equip_exp_rate", EQUIP_EXP_RATE_DEFAULT)
    try:
        rate = float(rates.get(rank, 0.0))
    except (TypeError, ValueError):
        rate = 0.0
    try:
        k = float(os.environ.get("GF_EQUIP_COST_K", "100") or 100)
    except ValueError:
        k = 100.0
    limit = float(_game_config_int("equip_lv_limit", EQUIP_LV_LIMIT_DEFAULT))
    try:
        cur = float((target or {}).get("equip_exp") or 0)
    except (TypeError, ValueError):
        cur = 0.0
    cap = math.ceil(rate * k * limit - cur) if rate > 0 else 0
    base = max(0.0, min(float(total_add or 0), float(cap)))
    cost = {}
    for key, col in EQUIP_POWERUP_COLS:
        try:
            ratio = float(spec[col] or 0)
        except (IndexError, TypeError, ValueError):
            ratio = 0.0
        if ratio > 0 and base > 0:
            v = int(math.ceil(ratio * base - 1e-9))
            if v:
                cost[key] = v
    return cost


def _equip_strengthen_exp(d, target, foods, capsules):
    """本次强化的 equip_add_exp（客户端 CalculateExpFromList 0x39944b8）。

        total = 0
        for food in foods:
            e = basic_equip_exp[food.rank]
            if food.equip_id == target.equip_id:
                e *= same_equip_exp_rate            (3)
            total += e
            if food.equip_exp >= 1:
                total += ceil(equipment_strengthen_ratio(0.8) * food.equip_exp)
        total = floor(total * (100 + reduction) / 100)
        capsule = floor(equip_intensive_exp(100) * count * (100+reduction)/100)
        add = total + capsule

    与旧实现的差异：不再乘 equip_exp_rate（客户端只在资源成本里用）；
    补上 0.8 × food.equip_exp；补 reduction 因子；胶囊单独 floor 后相加。
    reduction 取 GF_EQUIP_EXP_REDUCTION（默认 0：L1 没有 function_skill 行，
    家具减耗数据源缺失）。
    """
    basic = _game_config_star_floats("basic_equip_exp", BASIC_EQUIP_EXP_DEFAULT)
    same_rate = _game_config_float("same_equip_exp_rate",
                                   SAME_EQUIP_EXP_RATE_DEFAULT)
    ratio = _game_config_float("equipment_strengthen_ratio",
                               EQUIP_STRENGTHEN_RATIO_DEFAULT)
    intensive = _game_config_float("equip_intensive_exp",
                                   EQUIP_INTENSIVE_EXP_DEFAULT)
    reduction = _env_int("GF_EQUIP_EXP_REDUCTION", 0)
    factor = (100.0 + reduction) / 100.0
    tid = str((target or {}).get("equip_id") or "")
    food_total = 0.0
    for row in foods:
        star = _equip_rank_of(row.get("equip_id"))
        if star <= 0:
            continue
        e = float(basic.get(star, 0.0))
        if str(row.get("equip_id")) == tid:
            e *= same_rate
        food_total += e
        try:
            fexp = float(row.get("equip_exp") or 0)
        except (TypeError, ValueError):
            fexp = 0.0
        if fexp >= 1:
            food_total += math.ceil(ratio * fexp)
    food_total = math.floor(food_total * factor)
    capsule_exp = math.floor(
        intensive * max(0, int(capsules or 0)) * factor)
    return int(food_total + capsule_exp)


@handler("Equip/eatEquip")
def equip_eat_equip(uid, req):
    """装备强化（吃装备换经验；研发→装备强化面板「确定」）。

    请求（实抓 5×71B，见本节顶部注释）：
      {"equip_with_user_id":123830503,"cost_item50_num":0,"food":[124243057]}
    响应：普通 '#'+gzip JSON 信封，根对象 {"cost_item50_num": int,
    "equip_add_exp": int}（客户端各用 Contains 守卫取值，缺键安全；**必须 int**）。
    非明文 ack —— 不要加进 gfserver.PLAIN_ACK_ROUTES。

    落账（契约 rules①②④⑤）：
      · food 里的装备实例从 equip_with_user_info 移除；
      · item 50（装备胶囊）扣 cost_item50_num，不足按持有点到为止 + 留痕
        （客户端本地是无条件减，服务端不能写负数）；
      · 目标装备 equip_exp += equip_add_exp，并按 equip_exp_info 曲线重算
        equip_level（equip_lv_limit 封顶）——不写就会被重登回退；
      · 幂等/边界：food 里任一 id 不存在、是锁定装备（is_locked=1）、在队
        （team_id≠0）、或就是目标自己 → **整单拒绝**（不扣任何料、回 add=0），
        并留痕。实抓里同一请求体被重发 5 次，这个守卫正是防重复扣（rules⑤）。
    G2：5038 已在盘 → 带 food 的请求不再整单拒绝；经验按客户端
    CalculateExpFromList（0x39944b8）计算，资源成本按 GetResourceCost
    （0x3994f74，5038 powerup_* × base）在 apply 内原子扣除，资源不足同样
    整单拒绝。响应仍是 int 的 cost_item50_num / equip_add_exp。
    """
    target_key = str(req.get("equip_with_user_id") or "")
    try:
        capsules = max(0, int(req.get("cost_item50_num") or 0))
    except (TypeError, ValueError):
        capsules = 0
    raw = req.get("food")
    if isinstance(raw, dict):
        raw = list(raw.keys())
    elif not isinstance(raw, list):
        raw = [raw] if raw else []
    keys = []
    for x in raw:
        k = str(x.get("equip_with_user_id") if isinstance(x, dict) else x)
        if k and k not in ("", "0") and k not in keys:
            keys.append(k)
    keys = keys[:EQUIP_STRENGTHEN_FOOD_MAX]

    def apply(d):
        equips = d.get("equip_with_user_info") or {}
        if not isinstance(equips, dict):
            return {"add": 0, "cost": 0, "why": "no-table"}
        target = equips.get(target_key)
        if not isinstance(target, dict):
            return {"add": 0, "cost": 0, "why": "no-target"}
        if not keys and capsules <= 0:
            return {"add": 0, "cost": 0, "why": "no-material"}
        foods = []
        for k in keys:
            row = equips.get(k)
            if k == target_key:
                return {"add": 0, "cost": 0, "why": "self-food"}
            if not isinstance(row, dict):
                return {"add": 0, "cost": 0, "why": "missing-food:%s" % k}
            if str(row.get("is_locked") or "0") == "1":
                return {"add": 0, "cost": 0, "why": "locked-food:%s" % k}
            if str(row.get("team_id") or "0") not in ("", "0"):
                return {"add": 0, "cost": 0, "why": "team-food:%s" % k}
            foods.append(row)
        # 胶囊按**实扣数**折经验，不是请求数：不足时点到为止（见下），若按请求
        # 数折算就成了「扣 1 个胶囊发 N 个的经验」——拿 cost_item50_num=1000 配
        # 1 个胶囊即可白嫖 10 万经验。equip_add_exp 必须与 cost_item50_num 自洽，
        # 否则客户端按响应本地加经验/扣胶囊，两边一起脱勾。
        have = _item_num(d, EQUIP_CAPSULE_ITEM) if capsules else 0
        paid = min(have, capsules)
        gain = _equip_strengthen_exp(d, target, foods, paid)
        if gain <= 0:
            return {"add": 0, "cost": 0, "why": "zero-gain"}
        # 资源不足 → 整单拒绝（与 food/胶囊守卫同风格：不扣 food、不扣胶囊）
        powerup = _equip_powerup_cost(target, foods, gain)
        for k, need in powerup.items():
            if _wallet_num(d, k) < need:
                return {"add": 0, "cost": 0, "why": "no-resource:%s" % k,
                        "powerup": powerup}
        for k in keys:                      # 吃掉的装备从仓库移除
            equips.pop(k, None)
        if paid:
            state.add_item(d, EQUIP_CAPSULE_ITEM, -paid)
        if paid < capsules:
            state.log_note("Equip/eatEquip 装备胶囊(50) 不足：需 %d 有 %d 实扣 %d"
                           % (capsules, have, paid))
        paid_powerup = _pay_wallet(d, powerup)
        total = int(target.get("equip_exp") or 0) + gain
        old_exp = int(target.get("equip_exp") or 0)
        try:
            old_level = int(target.get("equip_level") or 0)
        except (TypeError, ValueError):
            old_level = 0
        limit = _game_config_int("equip_lv_limit", EQUIP_LV_LIMIT_DEFAULT)
        # 按曲线**加**等级，不重算绝对等级：客户端是
        # `level + GetLevelToBeAdded(v)`（0x399796c 起）的增量语义，而 L1 实测
        # 有 22/559 行的 equip_level 低于曲线值（多为 is_locked=1 且带校准历史的
        # 脏行）——重算绝对等级会与客户端本地显示的等级脱勾。
        gained = (_equip_level_of(total, limit)
                  - _equip_level_of(old_exp, limit))
        target["equip_exp"] = str(total)
        target["equip_level"] = str(min(limit, max(old_level, old_level + gained)))
        # 任务进度：装备强化（bingo eat_equip「进行 N 次装备强化」）；以及
        # 5188 identity=11「进行3次装备或妖精的强化」（type=upgrade_equip,
        # count=3，官方文案）——装备/妖精两个入口分别在 equip_eat_equip 与
        # fairy_eat_fairy 各记一次。本分支已在 gain>0 + 资源足够之后，失败
        # 早退都不会走到这里。
        _quest_tick(d, "eat_equip")
        _quest_tick(d, "upgrade_equip")
        return {"add": gain, "cost": paid, "why": "",
                "powerup": paid_powerup, "level": target["equip_level"]}

    res = state.mutate(apply, "Equip/eatEquip target=%s food=%s capsule=%d"
                             % (target_key, keys, capsules))
    if not isinstance(res, dict):
        res = {"add": 0, "cost": 0, "why": "err"}
    if res.get("why"):
        state.log_note("Equip/eatEquip 未落账 target=%s food=%s capsule=%d 原因=%s"
                       % (target_key, keys, capsules, res["why"]))
    print("[equip] eatEquip target=%s food=%s capsule=%d -> add_exp=%s cost=%s "
          "powerup=%s level=%s %s"
          % (target_key, keys, capsules, res.get("add"), res.get("cost"),
             res.get("powerup"), res.get("level"), res.get("why")), flush=True)
    return {"cost_item50_num": int(res.get("cost") or 0),
            "equip_add_exp": int(res.get("add") or 0)}


# ---------------------------------------------------------------- 装备校准（Equip/adjust / resumeAdjust）
# 实抓（本轮走通 UI，mission_bodies.log:12475 @16:51:14 / 12478 @16:51:43，另有
# 12310/12313/12316）：两条请求体都是 {"equip_with_user_id":124250427}（32B）；
# 当时都走未注册兜底（requests.log:139442-139447，resp=113B/121B）。
# URL 归属（RequestUrls::.cctor 0x2372e0c/e20/e34 把 'Equip/eatEquip'/'Equip/adjust'/
# 'Equip/resumeAdjust' 存进 +0x350/+0x358/+0x360；发送方
# ResearchEquipmentCalibrationController::RequestCalibrationEquipment 在 0x2f343d8
# `ldr x21,[x9,#0x358]`、RequestResetCalibrationEquipment 在 0x2f346a0 取 +0x360）。
#
# 响应（handler RequesttCalibrationEquipmentHandle row 97182 / VA 0x2f39748；
# RequesttResetCalibrationEquipmentHandle row 97184 / VA 0x2f3b110；两者都过
# GetBounsTypeAfterDict VA 0x2f39e24）：
#   · 根必须是 JSON **对象**：GetBounsTypeAfterDict 先 GetJsonType(0x5c31894)，
#     == 2(Array) → NDebug::LogError('校准返回值出错！') 并返回 null
#     （0x2f39eb8-0x2f39f6c）——**回数组会被判错**，所以这里回 dict。
#   · 每个键 = 属性名，值按 int 读（get_Item 0x5c2dffc → get_Int 0x5c2b488）→
#     CalculatePropertyValueByBase(raw, propId)(0x2f3b74c) → SetEquipAfterProperty。
#   · 键→propId 15 条（0x2f3a184..0x2f3afe4 的 switch 用例字面量）：见下表。
#   · 不在这 15 个里的键被静默忽略（b.ne → 0x2f3b0d4），不报错 → 只回本次
#     重掷到的属性即可（官方样本 last_adjust 每行 1 或 2 个键）。
# 非明文 ack（普通 '#'+gzip JSON 信封）——**不要**加进 gfserver.PLAIN_ACK_ROUTES。
EQUIP_CALIBRATION_ITEM = 44     # 校准点券（UserInfo::get_equipCalibration VA 0x3781a00 mov w0,#0x2c）
# 属性键（= 客户端 switch 的字面量）→ propId（客户端按出现顺序读，本表只用来
# 校验「是不是可回键」；propId 值记在注释里备查）
#   hit=1 pow=2 critical_harm_rate=3 critical_percent=4 night_view_percent=5
#   armor_piercing=6 dodge=7 armor=8 rate=9 damage_amplify=10 skill_level_up=11
#   damage_reduction=12 shield=13 bullet_number_up=14 speed=15
EQUIP_ADJUST_PROPS = ("hit", "pow", "critical_harm_rate", "critical_percent",
                      "night_view_percent", "armor_piercing", "dodge", "armor",
                      "rate", "damage_amplify", "skill_level_up",
                      "damage_reduction", "shield", "bullet_number_up", "speed")
EQUIP_ADJUST_RAW_MAX = 10000    # 原始 roll 上限（L1/样本里最大值就是 10000）


def _equip_adjust_cost(adjust_count):
    """本次装备校准成本 → ({资源键: 数量}, 点券数)。

    game_config `rectify_cost = "100,100,100,30,15"`：前 4 位 = mp/ammo/mre/part，
    第 5 位 = 档位缺失时的兜底；`rectify_voucher_cost = "1-5,2-10"` 用
    key = **该装备 adjust_count + 1** 查档（实机验收：首次校准 校准点券
    49516→49511 扣 5，面板随即显示下一次 10 ⇒ adjust_count=0 → 档 1 → 5 自洽）。
    """
    nums = []
    for x in _game_config_str("rectify_cost").split(","):
        try:
            nums.append(int(x.strip()))
        except ValueError:
            nums.append(0)
    fallback = nums[4] if len(nums) > 4 else 15
    cost = {}
    for k, v in zip(("mp", "ammo", "mre", "part"), nums[:4]):
        if v:
            cost[k] = v
    tier = int(adjust_count or 0) + 1
    voucher = fallback
    for part in _game_config_str("rectify_voucher_cost").split(","):
        kv = part.strip().split("-")
        if len(kv) == 2:
            try:
                if int(kv[0]) == tier:
                    voucher = int(kv[1])
            except ValueError:
                continue
    return cost, voucher


def _wallet_num(d, key):
    """四基础资源当前持有量（explore_info 是客户端钱包锚，缺键回 user_info）。"""
    try:
        ex = d.get("explore_info") or {}
        if ex.get(key) is not None:
            return int(ex.get(key) or 0)
        return int(state.ui(d).get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _pay_wallet(d, cost):
    """按**持有点到为止**扣四资源，返回实扣 {key: paid}。

    客户端在校准/强化面板本地是无条件减；服务端不能把 L1 写成负数
    （G4 明确要求「资源不足时实扣到 0 并留痕，不写负数」）。
    """
    paid = {}
    for k, need in (cost or {}).items():
        need = max(0, int(need or 0))
        if not need:
            continue
        have = _wallet_num(d, k)
        take = min(have, need)
        paid[k] = take
        if take < need:
            state.log_note("%s 资源不足：需 %d 有 %d 实扣 %d"
                           % (k, need, have, take))
    if paid:
        state.add_wallet(d, **{k: -v for k, v in paid.items() if v})
    return paid


def _equip_rollable_attrs(row):
    """该装备可被校准重掷的属性键（∈ 15 键表）。

    G1 口径：以 5038 列 6-19 的**非空列**为准（_equip_roll_spec）；同一
    equip_id 的键集固定，不是每次随机抽。5038 缺表/缺行时才退回「该行自身
    非零属性」，保证老账号数据仍可校准。skill_level_up（列 35）在 5038 里
    恒 0，不参与 roll；若行内确有值则一并允许（客户端 switch 里有这个键）。
    """
    spec = _equip_roll_spec(row.get("equip_id"))
    if spec:
        out = [a for a in EQUIP_ADJUST_PROPS if a in spec]
        if "skill_level_up" not in out:
            try:
                if int(row.get("skill_level_up") or 0) != 0:
                    out.append("skill_level_up")
            except (TypeError, ValueError):
                pass
        return out
    return [a for a in EQUIP_ADJUST_PROPS if int(row.get(a) or 0) != 0]


def _equip_adjust_reroll(row):
    """重掷该装备的可校准属性 → {属性: 新原始 roll}。

    G1：官方样本 last_adjust 每行 1 或 2 个键 → 本次只抽 1–2 个属性
    （70% 抽 1 个，30% 抽 2 个），不再把全部非零属性都重掷。
    值域仍是 [0, EQUIP_ADJUST_RAW_MAX] 均匀整数（官方分布未定，集中在此）。
    """
    attrs = _equip_rollable_attrs(row)
    if not attrs:
        return {}
    n = 1 if random.random() < 0.70 else 2
    n = min(n, len(attrs))
    chosen = random.sample(attrs, n)
    return {a: random.randint(0, EQUIP_ADJUST_RAW_MAX) for a in chosen}


@handler("Equip/adjust")
def equip_adjust(uid, req):
    """装备校准（研发→装备校准→选装备→校准）。请求 {equip_with_user_id}（实抓）。

    响应：普通 '#'+gzip JSON 信封，**根必须是对象**（回数组会被
    GetBounsTypeAfterDict 判成「校准返回值出错！」），键 = 本次重掷的属性名、
    值 = 新原始 roll（int）。非明文 ack，不要加进 PLAIN_ACK_ROUTES。

    成本（契约 rules①）：mp100/ammo100/mre100/part30（game_config rectify_cost
    前 4 位）+ 校准点券 item 44（rectify_voucher_cost 按 adjust_count+1 查档，
    首档 5，缺失兜底 15）。点券不足按持有点到为止 + 留痕（客户端本地是无条件减，
    服务端不写负数）；资源走 add_wallet（explore_info 钱包锚）。

    落账（rules②）：被重掷属性的新值写回 equip 行；`last_adjust` = **重掷前**
    这些属性的值，以 JSON 字符串存（官方样本形状：`{"critical_harm_rate":7500}`，
    紧凑分隔符无空格；L1 里数值有 int 也有 str 两种序列化，本实现统一写 int）；
    `adjust_count` += 1。

    可重掷属性与值域见 _equip_rollable_attrs / _equip_adjust_reroll —— 契约
    blocker② 明说这两条规则未定，本实现是标注过的本地移植口径。
    """
    key = str(req.get("equip_with_user_id") or "")

    def apply(d):
        row = _equip_row(d, key)
        if not isinstance(row, dict):
            return {"rolled": {}, "paid": 0, "why": "no-equip"}
        if str(row.get("is_locked") or "0") == "1":
            return {"rolled": {}, "paid": 0, "why": "target-locked"}
        attrs = _equip_rollable_attrs(row)
        if not attrs:
            return {"rolled": {}, "paid": 0, "why": "no-rollable-attr"}
        try:
            count = int(row.get("adjust_count") or 0)
        except (TypeError, ValueError):
            count = 0
        cost, voucher = _equip_adjust_cost(count)
        paid_cost = _pay_wallet(d, cost)
        paid = 0
        if voucher:
            have = _item_num(d, EQUIP_CALIBRATION_ITEM)
            paid = min(have, voucher)
            if paid:
                state.add_item(d, EQUIP_CALIBRATION_ITEM, -paid)
            if paid < voucher:
                state.log_note("Equip/adjust 校准点券(44) 不足：需 %d 有 %d 实扣 %d"
                               % (voucher, have, paid))
        before = {}
        for a in attrs:
            try:
                before[a] = int(row.get(a) or 0)
            except (TypeError, ValueError):
                before[a] = 0
        rolled = _equip_adjust_reroll(row)
        for a, v in rolled.items():
            row[a] = str(v)
        row["last_adjust"] = json.dumps(before, ensure_ascii=False,
                                        separators=(",", ":"))
        row["adjust_count"] = str(count + 1)
        _quest_tick(d, "adjust_equip")
        return {"rolled": rolled, "paid": paid, "why": "",
                "cost": cost, "paid_cost": paid_cost, "voucher": voucher}

    res = state.mutate(apply, "Equip/adjust equip=%s" % key)
    if not isinstance(res, dict):
        res = {"rolled": {}, "paid": 0, "why": "err"}
    if res.get("why"):
        state.log_note("Equip/adjust 未落账 equip=%s 原因=%s" % (key, res["why"]))
    print("[equip] adjust equip=%s -> rolled=%s cost=%s paid_cost=%s "
          "voucher=%s/%s %s"
          % (key, res.get("rolled"), res.get("cost"), res.get("paid_cost"),
             res.get("paid"), res.get("voucher"), res.get("why")), flush=True)
    return {k: int(v) for k, v in (res.get("rolled") or {}).items()}


@handler("Equip/resumeAdjust")
def equip_resume_adjust(uid, req):
    """装备校准还原（把属性还原成 last_adjust 记的上一次值）。请求
    {equip_with_user_id}（实抓 mission_bodies.log:12478）。

    **不扣任何东西**：契约 rules③ 实测该 handler 400 条指令内 UserInfo 写点
    0 个（对照 adjust 有 get/set mp/ammo/mre/part/equipCalibration）。
    响应同形状（同一个 GetBounsTypeAfterDict 解析）→ 回被还原的属性与新值。
    只还原 ∈ 15 键表的键（其余键客户端本来就会静默忽略）。
    """
    key = str(req.get("equip_with_user_id") or "")

    def apply(d):
        row = _equip_row(d, key)
        if not isinstance(row, dict):
            return {"restored": {}, "why": "no-equip"}
        if str(row.get("is_locked") or "0") == "1":
            return {"restored": {}, "why": "target-locked"}
        raw = row.get("last_adjust")
        if not isinstance(raw, str) or raw.strip() in ("", "0"):
            return {"restored": {}, "why": "no-last-adjust"}
        try:
            saved = json.loads(raw)
        except ValueError:
            return {"restored": {}, "why": "bad-last-adjust"}
        if not isinstance(saved, dict):
            return {"restored": {}, "why": "bad-last-adjust"}
        out = {}
        for a, v in saved.items():
            if a not in EQUIP_ADJUST_PROPS:
                continue
            try:
                iv = int(v)
            except (TypeError, ValueError):
                continue
            row[a] = str(iv)
            out[a] = iv
        return {"restored": out, "why": "" if out else "no-prop"}

    res = state.mutate(apply, "Equip/resumeAdjust equip=%s" % key)
    if not isinstance(res, dict):
        res = {"restored": {}, "why": "err"}
    if res.get("why"):
        state.log_note("Equip/resumeAdjust 未落账 equip=%s 原因=%s"
                       % (key, res["why"]))
    print("[equip] resumeAdjust equip=%s -> restored=%s %s"
          % (key, res.get("restored"), res.get("why")), flush=True)
    return {k: int(v) for k, v in (res.get("restored") or {}).items()}


@handler("Gun/contract")
def gun_contract(uid, req):
    """誓约（17:36:41 实抓 {gun_with_user_id}；该枪 favor 已满格、soul_bond=0
    → 契约即誓约）。

    客户端契约（GF.Battle.Gun::RequestContract 0x2c280f8 / RequestContractHandle
    0x2c28260 反汇编，2026-10-12）：请求只写 gun_with_user_id；处理函数**没有
    失败分支**——拿到响应就按 Contains('soul_bond_time') 取值、置誓约标志、
    调 UserInfo::set_ring(ring-1) 本地扣 1 枚戒指、触发誓约 Action（演出）。
    所以：
      · 「无戒指也放行」不是宽容，而是与客户端保持一致——客户端根本表达不出
        「服务端拒绝」，拒绝只会让本地已显示誓约的界面与存档脱勾；
      · 服务端必须同步扣戒指（否则重登回涨），库存 <=0 时钳在 0（不写负数）
        并在变更日志留痕；
      · 重复契约必须幂等（已 soul_bond=1 就回现状）：否则 favor_toplimit 会被
        翻倍两次（干跑实证 2000000→4000000）并多扣一枚戒指。
    好感满格的门在客户端 UI（本服务端不另设 gate，同上：加了只会脱勾）。"""
    gun_key = str(req.get("gun_with_user_id") or "")

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            return None
        if str(gun.get("soul_bond") or "0") == "1":
            return gun                 # 已誓约：幂等，不翻倍、不重复扣戒指
        gun["soul_bond"] = "1"
        gun["soul_bond_time"] = str(state.now())
        # 誓约后好感上限翻倍（客户端按 100→200 心显示，实测 2026-10-11）
        try:
            gun["favor_toplimit"] = str(int(gun.get("favor_toplimit") or 0) * 2)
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
            state.log_note("Gun/contract 无戒指仍放行 gun=%s ring=%s"
                           % (gun_key, "缺行" if ring is None
                              else ring.get("number")))
        return gun

    out = state.mutate(apply, "Gun/contract gun=%s" % gun_key)
    if out is None:
        return {"status": 0}
    d = state.load()
    return {"gun_with_user_info": d.get("gun_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}


# ================================================================ 工厂·人形（扩编/强化/拆解/改造/技能）
# 【2026-10-15 实机读屏 + 反汇编定案】
#  · 扩编核心成本：消耗 = 星级核心值 × 序列表[编制]。序列（实机 5 点：
#    M327 5★×1→15、Zas 5★×2→15、X95 5★×3→30、四式 4★×3→18、蝎式 3★×4→9）
#    = 1,1,2,3（编制 1..4）；星级核心值取 game_config
#    gun_recover_core "1:15,2:1,3:3,4:9,5:15"（2★=1/3★=3/4★=9/5★=15）。
#    同名副本抵 1 个星级核心值，材料槽数 = 同一序列（实机：×1→1 槽、×3→2 槽、
#    ×4→3 槽）。等级门槛（实机「扩编条件」）：1→10 / 2→30 / 3→70 / 4→90。
#  · 扩编响应 = **明文 ack**（RequestCombineHandle meta 78378 → CheckONE，
#    实机弹「程序运行错误」的根因）。
#  · 人形强化：Gun/eatGunIndex {gun_with_user_id} → 可选四键 {pow,hit,dodge,rate}
#    （RequestGetGunMaxValue.SuccessJsonHandleData meta 95863，逐键 Contains 守卫，
#    缺键客户端保留本地值）；Gun/eatGun {gun_with_user_id,item9_num,food[]} →
#    **必回**四键（FeedController::RequestEatGunHandle meta 79224 直接 get_Item）。
#    增益（FeedController::FeedValueCompute meta 79207 + Gun::get_feedX
#    meta 145760-145763）：每料每维 ratio = S/(S+gun_grow_M[k]/2)，S = 该料该维
#    「基础+强化」；基础 = ceil(基础表[0] × 枪种系数 × 5005 比例 / 基础表[1])
#    （Gun::UpdateData meta 145833，实机 M327 四维 13/8/8/39 逐项吻合）；
#    强化值 = 行内 pow/hit/dodge/rate 字段。增益 = floor(Σ ratio × gun_grow_N)；
#    增幅胶囊每粒 +1/维（客户端按缺口限流，服务端 200 兜底）。
#  · 拆解：Gun/retireGun 请求是**裸数组** [实例id,...]；RequestRetireGunHandle
#    （meta 79386）→ CheckONE。返还 = 5005 retire 四列 16-19 **原值**（不乘星级倍率，
#    实机 4★ M1873 预览 2/2/2 即原值）+ 核心 = gun_disassembly[rank-1]
#    （见 _gun_retire_refund / _gun_retire_core，契约「批次1-3」deviation 已修正）。
#  · 三改：Gun/mindupdate {gun_with_user_id}，JSON 响应键 mindupdate/equip_load/
#    prize_info/adjutant_skin_item（RequestGunMindupdate.SuccessJsonHandleData
#    meta 95297）；料 = 5005.mindupdate_consume（分号=mod 1/2/3 档）；
#    专属装备 = 5038 里 obtain_ids 含 "3" 且 fit_guns 命中该枪或其 MOD id 的行。
#  · 技能训练（开发）：5001 表 id = 技能组×100+等级（技能组 = 5005 skill1/skill2
#    列）；1-5 级 skill_up_time=0（秒完成），6-10 级每级 36000s；每级消耗
#    train_coin_type 币种 × train_coin_number（1/2/3 = user_info.coin1/2/3）。
#    训练态存 L1 `upgrade_act_info`（官方样本 schema：user_id/gun_with_user_id/
#    skill/upgrade_slot/fairy_with_user_id/sangvis_with_user_id/end_time/type；
#    type 1=人形 2=妖精 3=融合势力）+ 本地移植扩展键 to_level/timed/coin。

GUN_COMBINE_MULT = {1: 1, 2: 1, 3: 2, 4: 3}           # 实机序列（编制 1..4）
GUN_COMBINE_LEVEL_REQ = {1: 10, 2: 30, 3: 70, 4: 90}   # 实机「扩编条件」
GUN_FEED_KEYS = ("pow", "rate", "hit", "dodge")        # 与 gun_grow_M 同序（反汇编）
GUN_RETIRE_CORE = (0, 0, 1, 3, 5, 10)   # game_config gun_disassembly（**核心表**，索引 rank-1）
UPGRADE_ACT_KEY = "upgrade_act_info"
QUICK_TRAIN_ITEM = 8                                   # 快速训练契约


def _game_config_floats(name):
    """game_config 逗号列表 → float 列表（空/坏值跳过）。"""
    out = []
    for x in _game_config_str(name).split(","):
        x = x.strip()
        if not x:
            continue
        try:
            out.append(float(x))
        except ValueError:
            pass
    return out


def _stc_5005_row(gun_id):
    """5005 人形表行（列序见 data/stc/_5005_columns.json）。"""
    try:
        rows = stc("5005")
    except OSError:
        return None
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    for r in rows:
        if r and str(r[0]) == str(gun_id):
            return r
    return None


def _gun_rank_of(gun_id):
    """5005 rank 列（10）= 星级。"""
    r = _stc_5005_row(gun_id)
    try:
        return int(r[10])
    except (TypeError, IndexError, ValueError):
        return 0


def _combine_star_core(star):
    """星级核心值：game_config gun_recover_core "1:15,2:1,3:3,4:9,5:15"。"""
    for part in _game_config_str("gun_recover_core").split(","):
        kv = part.strip().split(":")
        if len(kv) == 2 and kv[0].strip() == str(star):
            try:
                return int(float(kv[1]))
            except ValueError:
                return 0
    return 0


def _combine_core_cost(star, number, dupe_count):
    """扩编一次（+1 编制）的核心消耗 = 星级核心值 × max(0, 序列[编制] - 副本数)。"""
    mult = GUN_COMBINE_MULT.get(int(number or 1), 1)
    return _combine_star_core(star) * max(0, mult - int(dupe_count or 0))


def _gun_type_attr(gun_id, attr_name):
    """gun_type_info 按枪种（5005 type 列）取系数（basic_attribute_*）。"""
    r = _stc_5005_row(gun_id)
    try:
        gtype = str(int(r[9]))
    except (TypeError, IndexError, ValueError):
        return 0.0
    try:
        for t in stc("gun_type_info"):
            if str(t.get("id")) == gtype:
                return float(t.get(attr_name) or 0)
    except (OSError, TypeError, ValueError):
        pass
    return 0.0


# 强化四维：key → (5005 比例列, 枪种系数列, 基础表, gun_grow_M 下标)
_GUN_FEED_SPEC = {
    "pow":   (21, "basic_attribute_pow",   "power_basic", 0),
    "rate":  (22, "basic_attribute_rate",  "rate_basic",  1),
    "hit":   (24, "basic_attribute_hit",   "hit_basic",   2),
    "dodge": (25, "basic_attribute_dodge", "dodge_basic", 3),
}


def _gun_base_stat(gun_id, key):
    """某枪该维的『基础值』= ceil(基础表[0] × 枪种系数 × 5005 比例 / 基础表[1])。

    公式来自 Gun::UpdateData（meta 145833；实机 M327 四维逐项吻合）。"""
    spec = _GUN_FEED_SPEC.get(key)
    if not spec:
        return 0
    col, attr_name, basic_name, _ = spec
    vals = _game_config_floats(basic_name)
    if len(vals) < 2 or not vals[1]:
        return 0
    r = _stc_5005_row(gun_id)
    try:
        ratio = float(r[col] or 0)
    except (TypeError, IndexError, ValueError):
        return 0
    attr = _gun_type_attr(gun_id, attr_name)
    if ratio <= 0 or attr <= 0:
        return 0
    return int(math.ceil(vals[0] * attr * ratio / vals[1]))


def _gun_feed_value(row, key):
    """该行该维『基础+强化』= 表算基础 + 行内强化值（pow/hit/dodge/rate 字段）。"""
    base = _gun_base_stat(str(row.get("gun_id") or ""), key)
    try:
        add = int(row.get(key) or 0)
    except (TypeError, ValueError):
        add = 0
    return base + add


def _feed_gains(food_rows):
    """喂食增益（四维）= floor(Σ 每料 ratio × gun_grow_N)（反汇编公式）。"""
    grow_m = _game_config_floats("gun_grow_M") or [100.0, 300.0, 50.0, 50.0]
    grow_n = (_game_config_floats("gun_grow_N") or [1.2])[0]
    out = {}
    for key in GUN_FEED_KEYS:
        idx = _GUN_FEED_SPEC[key][3]
        m = grow_m[idx] if idx < len(grow_m) else 100.0
        acc = 0.0
        for row in food_rows:
            s = _gun_feed_value(row, key)
            if s > 0 and m > 0:
                acc += s / (s + m / 2.0)
        out[key] = int(math.floor(acc * grow_n))
    return out


GUN_EAT_EXP_RATIO = 0.5          # 被吃人形累计经验 → 强化经验（系数推定）
GUN_EAT_MAX_EXP = 30283300       # game_config max_gun_exp 最后一档（120 级封顶）


def _gun_exp_value(row):
    """被吃人形折算的强化经验 = 当前累计经验 × GUN_EAT_EXP_RATIO。

    官方强化经验公式未落盘（客户端本地计算、不上行）；与妖精 eatFairy 同
    口径用累计 exp 折半，实机飘字对账后只改这里。
    """
    try:
        exp = int(row.get("gun_exp") or 0)
    except (TypeError, ValueError):
        exp = 0
    ratio = _game_config_float("gun_eat_exp_ratio", GUN_EAT_EXP_RATIO)
    return max(0, int(math.floor(max(0, exp) * ratio + 1e-9)))


def _gun_feed_stats(gun):
    """该枪当前四维（响应兜底用；缺字段按 0）。"""
    out = {}
    for key in GUN_FEED_KEYS:
        try:
            out[key] = int((gun or {}).get(key) or 0)
        except (TypeError, ValueError):
            out[key] = 0
    return out


def _gun_retire_refund(gun_id):
    """拆解返还的**四资源** = 5005 retire 四列（16-19）**原值**，不乘任何星级倍率。

    契约「批次1-3」deviation①：旧实现把它乘上 GUN_RETIRE_MULT[min(5,star)]
    （还把索引写成 star），是错的 —— 客户端回收预览（FactorySmallGunItemController.
    RetireItems VA 0x3652acc）只是把该枪对象的 +0x74/+0x78/+0x7c/+0x80 累加，
    **全程无乘法**；实机 4★ 柯尔特左轮（5005 id1=M1873 rank4 retire=[2,2,2,0]）
    预览就是 人力2/弹药2/口粮2（零件 0 不出行），旧服务端口径给的是 10/10/10。
    """
    r = _stc_5005_row(gun_id)
    out = {}
    if r is None:
        return out
    for name, col in (("mp", 16), ("ammo", 17), ("mre", 18), ("part", 19)):
        try:
            v = int(r[col] or 0)
        except (IndexError, TypeError, ValueError):
            v = 0
        if v:
            out[name] = v
    return out


def _gun_retire_core(star):
    """拆解返还的**核心**数 = game_config `gun_disassembly` 的第 (rank-1) 项。

    客户端 Data::RetireGetCore（meta 63328 / VA 0x219c3b8）就是读这个参数，
    Split(',') 后取 [rank-1]（0x219c508 `sub w9,w19,#1`）。本档
    gun_disassembly = "0,0,1,3,5,10" → 2★0 / 3★1 / 4★3 / 5★5 / 6★10，
    与实机 4★ 预览「核心 3」及面板注记「回收2星人形的武装不会获得核心」一致。
    （旧实现把这张表当成资源倍率用，见 _gun_retire_refund 的注释。）

    契约 blocker① 提到客户端还对每个逗号项做 Split('-') 取第二段，而本地
    game_config 的该值没有 '-' —— 实机 4★ 得 3 == [rank-1] 原值，故按原值取，
    不做 '-' 拆分。
    """
    try:
        star = int(star or 0)
    except (TypeError, ValueError):
        return 0
    if star <= 0:
        return 0
    nums = []
    for x in _game_config_str("gun_disassembly").split(","):
        try:
            nums.append(int(x.strip()))
        except ValueError:
            nums.append(0)
    if not nums:
        nums = list(GUN_RETIRE_CORE)
    i = star - 1
    return nums[i] if 0 <= i < len(nums) else 0


# 三改（Gun/mindupdate）料口径：
#   核心 item 10 持有量在 **user_info.core**（L1 无 item 10 行；实机读屏
#   「核心 9170」== l1.json user_info.core）；
#   记忆碎片 item 45 走 item_with_user_info（客户端 UserInfo::get/set_memoryPiece
#   镜像的就是 item 45）；
#   MOD id 偏移 = game_config gun_mindupdate_indexs（本档 20000）。
MINDUPDATE_CORE_ITEM = 10
MINDUPDATE_IDX = 20000


def _mindupdate_base_id(gun_id):
    """枪 id 规范化：MOD 变体（20000+原id）→ 原 id。

    三改后 gun_id 是 MOD 变体（官方样本 44/44 已改枪都是 20000+原id，
    偏移 = game_config gun_mindupdate_indexs = 20000），而 5005 的 MOD 行
    `mindupdate_consume`（列 52）是**空串**（实测 20002/20005/20029 都是 ""）
    ⇒ 不规范化则 MOD2/3 查不到料、零消耗。
    """
    try:
        gid = int(gun_id)
    except (TypeError, ValueError):
        return 0
    idx = _game_config_int("gun_mindupdate_indexs", MINDUPDATE_IDX)
    if idx > 0 and gid >= idx:
        return gid - idx
    return gid


def _mindupdate_cost(gun_id, level):
    """三改第 level 档消耗：5005.mindupdate_consume "10:20,45:200;10:40,...;..."。

    查表前先把 gun_id 规范化（MOD 变体的 5005 行该列为空串，见 _mindupdate_base_id）。
    """
    r = _stc_5005_row(_mindupdate_base_id(gun_id))
    try:
        stages = str(r[52] or "").split(";")
    except (TypeError, IndexError):
        return {}
    if level < 1 or level > len(stages):
        return {}
    out = {}
    for part in stages[level - 1].split(","):
        kv = part.strip().split(":")
        if len(kv) == 2:
            try:
                out[int(kv[0])] = int(kv[1])
            except ValueError:
                pass
    return out


def _mindupdate_have(d, item_id):
    """该料的当前持有量。**核心（item 10）不在 item_with_user_info**——L1 实测
    没有 item 10 行，持有量是 user_info.core（实机读屏：心智升级界面底部
    「核心 9170」== l1.json user_info.core=9170；官方样本 samples.json 同项
    1198 也只在 user_info）。记忆碎片（item 45）走 item_with_user_info。"""
    if int(item_id) == MINDUPDATE_CORE_ITEM:
        try:
            return int((state.ui(d)).get("core") or 0)
        except (TypeError, ValueError):
            return 0
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == str(item_id):
            try:
                return int(it.get("number") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _mindupdate_take(d, item_id, num):
    """扣该料（调用前必须已用 _mindupdate_have 校验过）。"""
    if int(item_id) == MINDUPDATE_CORE_ITEM:
        state.add_res(d, core=-int(num))
        return True
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == str(item_id):
            it["number"] = str(int(it.get("number") or 0) - int(num))
            return True
    return False


def _first_free_equip_slot(gun, max_slot=3):
    """该枪第一个空装备槽（1..max_slot）。上限取 3：客户端 equip_load 的槽位
    循环就是 i=1..3（0x2e9ab00→0x2e9ad20，i+1<4），第 4 槽它够不到。"""
    for i in range(1, max_slot + 1):
        if str(gun.get("equip%d" % i) or "0") in ("", "0"):
            return i
    return 0


def _mindupdate_level_req(level):
    """game_config mindupdate_condition "1-100-1000000,..." → (等级, 经验)。"""
    for part in _game_config_str("mindupdate_condition").split(","):
        kv = part.strip().split("-")
        if len(kv) >= 3 and kv[0].strip() == str(level):
            try:
                return int(kv[1]), int(kv[2])
            except ValueError:
                pass
    return 0, 0


# 三改专属装备（5038 里 obtain_ids 含 "3" 且 fit_guns 非空）的**回退表**，
# 每行 = (装备 id, fit_guns 原文, obtain_ids 原文)，共 25 条（与 5038 实表同）。
_EXCLUSIVE_EQUIP_FALLBACK = (
    (59, '36', '3'),
    (60, '57,20057', '3'),
    (61, '75,20075', '3'),
    (62, '20026,26', '3'),
    (86, '39,20039', '3'),
    (91, '54', '3'),
    (92, '101,102,103,20103,20101', '3,3048'),
    (106, '20065,65', '3,3049'),
    (107, '88,20088', '3'),
    (119, '69', '3'),
    (133, '20007,7', '3'),
    (165, '72', '3'),
    (485, '20002', '3'),
    (486, '20005', '3'),
    (487, '20029', '3'),
    (488, '20012', '3'),
    (489, '20044', '3'),
    (490, '20061', '3'),
    (491, '20063', '3'),
    (492, '20064', '3'),
    (493, '20001', '3'),
    (494, '20053', '3'),
    (495, '20050', '3'),
    (496, '20046', '3'),
    (497, '20060', '3'),
)
def _exclusive_equip_id(gun_id):
    """三改专属装备：5038 里 obtain_ids（列 51）含 "3" 且 fit_guns（列 36）命中
    该枪或其 MOD id（20000+id）的行；命中 MOD id 优先。

    5038 不在盘时改用 _EXCLUSIVE_EQUIP_FALLBACK（同表 25 行的三元组）——旧行为是
    直接 return 0，三改永远走「未发专属装备」，equip_load 永不出现（2026-10-16
    直连复验失败项）；表一旦落盘 stc() 自动接管。
    """
    gid = str(gun_id)
    mgid = str(20000 + int(gid)) if gid.isdigit() else ""
    try:
        rows = stc("5038")
    except OSError:
        pairs = list(_EXCLUSIVE_EQUIP_FALLBACK)
    else:
        if isinstance(rows, dict):
            rows = rows.get("rows") or []
        pairs = []
        for r in rows:
            try:
                pairs.append((int(r[0]), str(r[36]), str(r[51])))
            except (IndexError, TypeError, ValueError):
                continue
    best = 0
    for eid, fits_s, obtain in pairs:
        fits = fits_s.split(",")
        if "3" not in obtain.split(","):
            continue
        if mgid and mgid in fits:
            return eid
        if gid in fits and not best:
            best = eid
    return best


def _skill_group_of(gun_id, skill):
    """技能组 id = 5005 skill1/skill2 列（32/33）。"""
    r = _stc_5005_row(gun_id)
    try:
        return int(r[31 + int(skill)] or 0)
    except (TypeError, IndexError, ValueError):
        return 0


# 5001（技能训练表，id = 技能组×100+等级）不在盘时的**回退表**。
# 数据来源 = data/cdn/stc_package.zip 内 5001.stc（已解析副本 gfport/port/out/stc/
# tables2/5001.json，22430 行 × 60 列）。按 handlers 实际可达的口径收缩：
# _skill_group_of 只取 5005 skill1/skill2（列 32/33）引用的 **608 个技能组**，
# 它们逐级 (时长, 币种, 数量) 去重后只有 **6 种轮廓**（None = 该级无行）。
# 表一旦落盘 stc("5001") 自动接管。
_SKILL_PROFILES = (
    ((0, 1, 0), (0, 1, 100), (0, 1, 200), (0, 1, 300), (0, 2, 120), (36000, 2, 200), (36000, 2, 300), (36000, 2, 400), (36000, 3, 200), (36000, 3, 300)),
    ((0, 1, 0), None, None, None, None, None, None, None, None, None),
    ((0, 3, 300), None, None, None, None, None, None, None, None, None),
    ((0, 4, 0), None, None, None, None, None, None, None, None, None),
    ((0, 4, 0), (0, 4, 300), (0, 4, 400), (0, 4, 500), (0, 4, 600), (36000, 4, 800), (36000, 5, 200), (36000, 5, 300), (36000, 5, 400), (36000, 5, 600)),
    ((0, 1, 0), (0, 1, 0), (0, 1, 0), (0, 1, 0), (0, 1, 0), (36000, 1, 0), (36000, 1, 0), (36000, 1, 0), (36000, 1, 0), (36000, 1, 0)),
)
# 轮廓下标 → 技能组（单元素也留尾逗号，避免退化成 int）。
_SKILL_GROUPS_BY_PROFILE = (
    (  # profile 0：575 个组
        100101, 100102, 100104, 100107, 100108, 100109, 100110, 100111, 100112, 100114, 100115, 100116, 100117, 100118, 100121, 100122, 100124, 100125, 100201, 100202, 100203, 100204, 100206, 100207, 100301, 100401, 100402, 100403, 100404, 100406, 100407, 100408, 100412, 100413, 100414, 100417, 100501, 100502, 100503, 100504, 100511, 100602, 100610, 100701, 100802, 100804, 100805, 101302, 101309, 101401, 101403, 101410, 101502, 101504, 101601, 101602, 101603, 101604, 101701, 101702, 101703, 101704, 101705, 101802, 101803, 101903, 101904, 102002, 102003, 102101, 102102, 102103, 102109, 102110, 102112, 102113, 102115, 102116, 102117, 102201, 102202, 102203, 102204, 102205, 102301, 102302, 102303, 102304, 102401, 102402, 102403, 102503, 102504, 102505, 102603, 102604, 102705, 102706, 102707, 102708, 102805, 102808, 102815, 102905, 103004, 103005, 103105, 103202, 103203, 104101, 105001, 105101, 105102, 105103, 105104, 105105, 105106, 105201, 105202, 105203, 105204, 105302, 105303, 105403, 105404, 105405, 105502, 105604, 105705, 105709, 105902, 105903, 105904, 106004, 106101, 106203, 106304, 106404, 106406, 106407, 106501, 106601, 106701, 106801, 106901, 107001, 107101, 107301, 107401, 107501, 107601, 107701, 107801, 107907, 108001, 108201, 108401, 108501, 108607, 108701, 108803, 108901, 109001, 109101, 109401, 109501, 109701, 110001, 110018, 110021, 110022, 110028, 110029, 110041, 110042, 110045, 110046, 110047, 110048, 110049, 110051, 110052, 110054, 110059, 110062, 110066, 110067, 110094, 110104, 110201, 110301, 110401, 110501, 110701, 110801, 110901, 111001, 111201, 111301, 111401, 111506, 111601, 111701, 111901, 112001, 112101, 112201, 112401, 112501, 112601, 112701, 112801, 112901, 113001, 113101, 113201, 113401, 113501, 113601, 113801, 113901, 115602, 115701, 115801, 115901, 116001, 116101, 116203, 116301, 116401, 116501, 116601, 116701, 116801, 117301, 117401, 117501, 117901, 118001, 118002, 118003, 119001, 119101, 119201, 119301, 119601, 119701, 120007, 120106, 120401, 120506, 120701, 120801, 121401, 121501, 121601, 121801, 122007, 200201, 301502, 710101, 710201, 710301, 710401, 710501, 710601, 740001, 740002, 740003, 740004, 740008, 740009, 740025, 740026, 740027, 740034, 740037, 740038, 740039, 740040, 740041, 740045, 740052, 740057, 740062, 740068, 740076, 740077, 740078, 740084, 740088, 740090, 740092, 740093, 740095, 740097, 740101, 740102, 740104, 740105, 744001, 750011, 750027, 750068, 750075, 750141, 750148, 750168, 750188, 750196, 750198, 750199, 750213, 750215, 750242, 750247, 750252, 750265, 750300, 750301, 750316, 750318, 750323, 750324, 750334, 750340, 750348, 750361, 750382, 750473, 750483, 750509, 750517, 750523, 750528, 750539, 750542, 750545, 750602, 750610, 750690, 750693, 750710, 750711, 750712, 750746, 750749, 750754, 750755, 750756, 750799, 750800, 750801, 750831, 750837, 750845, 750900, 750907, 750913, 750923, 750924, 750940, 759042, 759151, 800101, 800102, 800304, 800307, 800401, 800402, 800504, 800505, 800602, 800605, 800702, 800703, 800801, 800802, 800901, 800902, 801002, 801003, 801101, 801108, 801201, 801302, 801303, 801414, 801417, 801501, 801502, 801601, 801602, 801701, 801702, 801801, 801804, 801901, 801902, 802001, 802002, 802101, 802102, 802201, 802203, 802301, 802303, 802502, 802504, 802506, 802601, 802602, 802701, 802708, 802710, 802801, 802802, 802901, 802902, 803001, 803003, 803101, 803105, 803201, 803205, 803301, 803302, 803412, 803413, 803501, 803502, 803601, 803604, 803701, 803702, 803801, 803802, 803901, 803904, 804001, 804002, 804101, 804102, 804201, 804203, 900214, 900215, 900216, 900217, 900218, 900225, 900252, 900255, 900266, 900267, 900269, 900270, 900274, 900287, 900294, 900401, 900411, 900418, 900518, 900622, 900623, 900626, 900628, 900680, 900692, 900704, 900713, 900721, 900763, 900801, 900811, 900815, 900823, 900845, 900850, 900860, 900866, 900880, 900882, 900886, 900887, 900893, 900894, 900910, 900971, 900991, 901011, 901051, 901056, 901061, 901070, 901075, 901298, 902130, 902132, 902137, 902138, 902142, 902148, 902155, 902158, 902223, 902233, 902234, 902235, 902236, 902237, 902241, 902243, 902294, 902299, 902304, 902312, 902315, 902390, 902395, 902403, 902418, 902425, 992232, 992431, 992432, 992495, 992501, 992510, 992514, 992515, 992517, 992521, 992527, 992529, 992530, 992539, 992544, 1000302, 1000601, 1000701, 1000801, 1000901, 1000905, 1001902, 1002005, 1002501, 1002601, 1002701, 1002801, 1003501, 1003620, 1005701, 1007301, 1007401, 1007501, 1007601, 1007701, 1008005, 1008501, 1008601, 1008701, 1008801, 1008901, 1009001, 1010501, 1010601, 1010701, 1010801, 1010901, 1011601, 1011701, 4026061, 4026062,
    ),
    (  # profile 1：28 个组
        117602, 118105, 118128, 118129, 118133, 118134, 118154, 118155, 118168, 118169, 403414, 406601, 450701, 501040, 501041, 501071, 501072, 600207, 700201, 700202, 700203, 700204, 701001, 701002, 701003, 701004, 900107, 900943,
    ),
    (  # profile 2：1 个组
        118106,
    ),
    (  # profile 3：2 个组
        600310, 600408,
    ),
    (  # profile 4：1 个组
        900515,
    ),
    (  # profile 5：1 个组
        901087,
    ),
)
_SKILL_GROUP_PROFILE = None


def _skill_profile_of(group):
    """技能组 → _SKILL_PROFILES 下标（首次调用时建反向表）。查不到 → None。"""
    global _SKILL_GROUP_PROFILE
    if _SKILL_GROUP_PROFILE is None:
        m = {}
        for i, groups in enumerate(_SKILL_GROUPS_BY_PROFILE):
            for g in groups:
                m[g] = i
        _SKILL_GROUP_PROFILE = m
    try:
        return _SKILL_GROUP_PROFILE.get(int(group))
    except (TypeError, ValueError):
        return None


def _skill_level_cfg(group, level):
    """5001 行（id = 技能组×100+等级）→ (时长秒, 币种, 数量)。

    server/data/stc/5001.json 不在盘时（真源 data/cdn/stc_package.zip；已解析副本
    gfport/port/out/stc/tables2/5001.json，22430 行 × 60 列）改用模块级回退表：
    _skill_group_of 只会产出 5005 列 32/33 引用的 **608 个技能组**，它们逐级
    (时长, 币种, 数量) 去重后只有 **6 种轮廓**（_SKILL_PROFILES）。——旧行为是表
    不在盘就恒回 None → Gun/skillUpgrade 恒 no-cfg、快速完成恒 no-act，整条技能
    训练链在实机不可用（2026-10-16 直连复验失败项）；表一旦落盘 stc() 自动接管。
    """
    try:
        rows = stc("5001")
    except OSError:
        idx = _skill_profile_of(group)
        try:
            lv = int(level)
        except (TypeError, ValueError):
            return None
        # 妖精技能组（9001xx/9002xx…）不在 _SKILL_GROUPS_BY_PROFILE 里；
        # 5001 实测它们与 profile 0 的逐级轮廓完全一致（900110/900111 等
        # 1-5 级 0 秒、6-10 级 36000 秒，币种 1/2/3 递增）→ 用 profile 0 兜底。
        if idx is None:
            try:
                g = int(group)
            except (TypeError, ValueError):
                return None
            if 900100 <= g <= 901999:
                idx = 0
        if idx is None or not 1 <= lv <= len(_SKILL_PROFILES[idx]):
            return None
        return _SKILL_PROFILES[idx][lv - 1]
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    want = str(int(group) * 100 + int(level))
    for r in rows:
        if r and str(r[0]) == want:
            try:
                return (int(r[52] or 0), int(r[40] or 0), int(r[41] or 0))
            except (IndexError, TypeError, ValueError):
                return None
    return None


def _fairy_skill_group(fairy_id):
    """妖精技能组 = 5115 列 13（如 900110）。表/行缺失/非数字 → 900110。

    5115 的该列对特殊妖精是 '*8' 这类占位（不是技能组）→ 退回通用组
    900110；5001 里 9001xx 组与通用 profile 同轮廓（见 _skill_level_cfg）。
    """
    info = _fairy_table_row(fairy_id)
    if info:
        try:
            g = int(info[1])
            if 900000 <= g <= 999999:
                return g
        except (TypeError, ValueError):
            pass
    return 900110


def _fairy_skill_max(group=None):
    """妖精技能等级上限：5001 该组最大 level；表/组缺失回退 10。

    5001 实测妖精组（900110/900111/…）都是 1..10 级，2..5 级 0 秒、
    6..10 级 36000 秒。表落盘后这里自动以表为准，不再硬编码。
    """
    if group:
        mx = 0
        for r in _stc_rows("5001"):
            try:
                if int(r[2]) == int(group):
                    mx = max(mx, int(r[3]))
            except (IndexError, TypeError, ValueError):
                continue
        if mx > 0:
            return mx
    return 10


def _skill_train_plan_group(group, cur_level, to_level):
    """(总时长, 计时级数, {币种: 数量})；等级超界/查表失败 → None。"""
    if group <= 0 or to_level <= cur_level:
        return None
    dur, timed, coins = 0, 0, {}
    for lv in range(cur_level + 1, to_level + 1):
        cfg = _skill_level_cfg(group, lv)
        if cfg is None:
            return None
        t, ctype, cnum = cfg
        dur += t
        if t > 0:
            timed += 1
        if ctype > 0 and cnum > 0:
            coins[ctype] = coins.get(ctype, 0) + cnum
    return dur, timed, coins


def _skill_train_plan(gun_id, skill, cur_level, to_level):
    """(总时长, 计时级数, {币种: 数量})；等级超界/查表失败 → None。"""
    group = _skill_group_of(gun_id, skill)
    return _skill_train_plan_group(group, cur_level, to_level)


def _upgrade_acts(d):
    """L1 upgrade_act_info（列表）——人形/妖精/融合势力共用训练表。"""
    acts = d.get(UPGRADE_ACT_KEY)
    if not isinstance(acts, list):
        acts = d[UPGRADE_ACT_KEY] = []
    return acts


def _apply_gun_skill_act(d, act):
    """把一条人形技能训练 act 结算落账（gun.skillN = to_level）。"""
    gun = _gun_row_by_id(d, str(act.get("gun_with_user_id") or ""))
    if gun is None:
        return False
    try:
        skill = int(act.get("skill") or 1)
        to_level = int(act.get("to_level") or 0)
    except (TypeError, ValueError):
        return False
    if to_level <= 0:
        to_level = int(gun.get("skill%d" % skill) or 0) + 1
    field = "skill%d" % skill
    gun[field] = str(max(int(gun.get(field) or 0), to_level))
    # 任务进度：技能升级（carnival_task_info / bingo upgrade =「累计升级
    # 人形/妖精技能」；upgrade_skill 是 5188 之外的同义键）。三条落账函数
    # （人形/妖精/融合势力）都在这里记，登录到点结算与立即完成同一条路径。
    _quest_tick(d, "upgrade", "upgrade_skill")
    return True


def _pay_quick_train(d, need):
    """扣快速训练契约（item 8，5000 行 8 code="Quick_Training"）。

    口径同 Squad/upSkill（handlers.py:6570-6581）：**不足按持有点到为止 + 留痕**，
    不把库存写成负数；缺行（_item_num 回 0）也只 log 不静默——客户端
    SkillQuicklyFinishHandle 0x385c3b0 是 `sub w1,w21,#1` 无条件 -1，服务端
    静默不扣就会与本地计数脱勾（客户端计数 1360 == l1.json item 8，实机读屏
    2026-10-15 对账）。返回实扣数。
    """
    need = int(need or 0)
    if need <= 0:
        return 0
    have = _item_num(d, QUICK_TRAIN_ITEM)
    paid = min(have, need)
    if paid:
        state.add_item(d, QUICK_TRAIN_ITEM, -paid)
    if paid < need:
        state.log_note("快速训练契约(8) 不足：需 %d 有 %d 实扣 %d"
                       % (need, have, paid))
    return paid


def _apply_fairy_skill_act(d, act):
    """把一条妖精技能训练 act 结算落账（fairy.skill_lv = to_level）。"""
    fairies = d.get("fairy_with_user_info") or {}
    row = fairies.get(str(act.get("fairy_with_user_id") or "")) \
        if isinstance(fairies, dict) else None
    if not isinstance(row, dict):
        return False
    try:
        to_level = int(act.get("to_level") or 0)
    except (TypeError, ValueError):
        return False
    try:
        cur = int(row.get("skill_lv") or 0)
    except (TypeError, ValueError):
        cur = 0
    if to_level <= 0:
        to_level = cur + 1
    group = _fairy_skill_group(row.get("fairy_id"))
    row["skill_lv"] = str(max(cur, min(to_level, _fairy_skill_max(group))))
    # 任务进度：妖精技能升级同记 upgrade / upgrade_skill（口径同
    # _apply_gun_skill_act；bingo「技能升级」写明人形、妖精皆可）。
    _quest_tick(d, "upgrade", "upgrade_skill")
    return True


def _apply_sangvis_skill_act(d, act):
    """把一条融合势力技能训练 act 结算落账（skillN = to_level）。"""
    key = str(act.get("sangvis_with_user_id") or "")
    row = None
    for r in d.get("sangvis_with_user_info") or []:
        if str(r.get("id")) == key:
            row = r
            break
    if row is None:
        return False
    try:
        skill = int(act.get("skill") or 1)
        to_level = int(act.get("to_level") or 0)
    except (TypeError, ValueError):
        return False
    field = "skill%d" % skill
    try:
        cur = int(row.get(field) or 0)
    except (TypeError, ValueError):
        cur = 0
    if to_level <= 0:
        to_level = cur + 1
    cap = _sangvis_skill_max(row.get("sangvis_id"), skill)
    row[field] = str(max(cur, min(to_level, cap)))
    # 任务进度：融合势力技能升级同记 upgrade / upgrade_skill。
    _quest_tick(d, "upgrade", "upgrade_skill")
    return True


def _upgrade_act_type(a):
    """upgrade_act_info 行类型：显式 type（"1" 人形 / "2" 妖精 / "3"
    融合势力）优先；缺 type 的旧格式残留行按非零 id 字段推断：
    fairy_with_user_id → "2"，sangvis_with_user_id → "3"，
    gun_with_user_id → "1"；都没有/显式非法 type → None（调用方跳过）。"""
    if not isinstance(a, dict):
        return None
    raw_typ = a.get("type")
    typ = str(raw_typ) if raw_typ is not None else ""
    if typ in ("1", "2", "3"):
        return typ
    if raw_typ not in (None, ""):
        return None

    def _nonzero(field):
        v = a.get(field)
        if v in (None, "", 0, "0"):
            return False
        try:
            return int(v) != 0
        except (TypeError, ValueError):
            return False

    if _nonzero("fairy_with_user_id"):
        return "2"
    if _nonzero("sangvis_with_user_id"):
        return "3"
    if _nonzero("gun_with_user_id"):
        return "1"
    return None


def settle_gun_upgrade(d):
    """把**到点**的技能训练结算掉（人形 type=1 / 妖精 type=2 / 融合势力
    type=3 共用 upgrade_act_info），返回结算条数。幂等。

    G5/G8：type=2 写 fairy.skill_lv，type=3 写 sangvis.skillN；到点才结算，
    未到点的行原样保留。2026-12-15：缺 type 的旧格式残留行经
    `_upgrade_act_type` 按非零 id 推断类型后同样结算并移除。
    """
    acts = d.get(UPGRADE_ACT_KEY)
    if not isinstance(acts, list) or not acts:
        return 0
    now = state.now()
    n = 0
    for a in list(acts):
        if not isinstance(a, dict):
            continue
        typ = _upgrade_act_type(a)
        if typ not in ("1", "2", "3"):
            continue
        try:
            due = int(a.get("end_time") or 0)
        except (TypeError, ValueError):
            due = 0
        if due > now:
            continue
        if typ == "1":
            _apply_gun_skill_act(d, a)
        elif typ == "2":
            _apply_fairy_skill_act(d, a)
        else:
            _apply_sangvis_skill_act(d, a)
        acts.remove(a)
        n += 1
    return n


def settle_gun_upgrade_now():
    """登录/进主界面路径的到点结算（没到点不写盘）。

    G5/G8 扩展：type 1/2/3（人形/妖精/融合势力）都在这里结算，避免到点训练
    不落账。缺 type 的旧格式行按 `_upgrade_act_type` 推断后同样计入到点判断。
    """
    acts = l1().get(UPGRADE_ACT_KEY)
    if not isinstance(acts, list) or not acts:
        return 0
    now = state.now()
    due = False
    for a in acts:
        if not isinstance(a, dict):
            continue
        if _upgrade_act_type(a) not in ("1", "2", "3"):
            continue
        try:
            if int(a.get("end_time") or 0) <= now:
                due = True
                break
        except (TypeError, ValueError):
            continue
    if not due:
        return 0
    return state.mutate(settle_gun_upgrade,
                        "settleGunUpgrade: 到点技能训练结算(人形/妖精/融合势力)")


@handler("Gun/combineGun")
def gun_combine(uid, req):
    """扩编（2026-10-15 重做：**明文 ack** + 核心扣费）。

    请求 {gun_with_user_id, combine:[同名实例id,...]}（combine=被吃掉的同名
    人形**实例 id**，CombineController::RequestCombine 写 arrItem[i].gun.id）。
    响应必须是明文 ack []（RequestCombineHandle meta 78378 → CheckONE，
    实机点「扩编」弹「程序运行错误」的根因）。核心消耗见
    _combine_core_cost（实机读屏定案）；同名副本每只抵 1 个星级核心值。

    健壮性（沿用 2026-10-12 G-S4 复核）：
      · 锁定的副本（is_locked=1）与在队副本（team_id!=0）**不吃**（客户端材料
        列表 CanShowInMaterialList 已按这两项过滤，服务端补齐对称）；
      · 副本带的装备先解绑回仓库；
      · 目标 number 非数字（脏数据）**拒绝整单**；缺字段/空串按 1 处理。"""
    gun_key = str(req.get("gun_with_user_id") or "")
    combine = req.get("combine", [])
    if not isinstance(combine, list):
        return {"_combine_error": "materials"}

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            return "no-gun"
        raw_num = gun.get("number")
        if raw_num in (None, ""):
            cur = 1
        else:
            try:
                cur = int(raw_num)
            except (TypeError, ValueError):
                state.log_note("Gun/combineGun number 非法，拒绝 gun=%s number=%r"
                               % (gun_key, raw_num))
                return "bad-number"
        if cur < 1:
            return "bad-number"
        if cur >= GUN_LINK_MAX:
            state.log_note("Gun/combineGun 已满编 gun=%s number=%d"
                           % (gun_key, cur))
            return "full"
        # 先收集有效副本（同名/未锁/不在队，与客户端材料列表过滤对称）
        valid = []
        for cid in combine:
            row = _gun_row_by_id(d, str(cid))
            if row is None or row is gun:
                continue
            if str(row.get("gun_id")) != str(gun.get("gun_id")):
                continue
            if str(row.get("is_locked") or "0") not in ("", "0"):
                state.log_note("Gun/combineGun 跳过锁定副本 %s" % cid)
                continue
            if str(row.get("team_id") or "0") not in ("", "0"):
                state.log_note("Gun/combineGun 跳过在队副本 %s" % cid)
                continue
            if row not in valid:
                valid.append(row)
        star = _gun_rank_of(gun.get("gun_id"))
        req_level = GUN_COMBINE_LEVEL_REQ.get(cur, 0)
        try:
            gun_level = int(gun.get("gun_level") or 0)
        except (TypeError, ValueError):
            gun_level = 0
        if req_level and gun_level < req_level:
            state.log_note("Gun/combineGun 等级不足（客户端应已拦）gun=%s lv=%s<%s"
                           % (gun_key, gun_level, req_level))
            return "level"
        if len(valid) != len(combine) or len(valid) > GUN_COMBINE_MULT[cur]:
            return "materials"
        need = _combine_core_cost(star, cur, len(valid))
        wallet = state.ui(d)
        if len(valid) < GUN_COMBINE_MULT[cur] and need <= 0:
            return "missing-cost"
        try:
            have = int(wallet.get("core") or 0)
        except (TypeError, ValueError):
            return "no-core"
        if need > have:
            state.log_note("Gun/combineGun insufficient core gun=%s need=%d have=%d" % (gun_key,need,have))
            return "no-core"
        if need:
            wallet["core"] = str(have - need)
        rows = d.setdefault("gun_with_user_info", [])
        for row in valid:
            for i in range(1, 5):
                eq = str(row.get("equip%d" % i) or "0")
                if eq not in ("", "0"):
                    _equip_unbind(d, eq, row.get("id"))
                    row["equip%d" % i] = "0"
            rows.remove(row)
        previous_hp = _gun_max_hp(gun)
        gun["number"] = str(cur + 1)
        _adjust_gun_hp(gun, previous_hp)
        return "ok star=%s cost=%d dupes=%d" % (star, need, len(valid))

    res = state.mutate(apply, "Gun/combineGun gun=%s combine=%s"
                       % (gun_key, combine))
    if isinstance(res, str) and res.startswith("ok"):
        state.log_note("Gun/combineGun -> %s" % res)
        return []
    return {"_combine_error": str(res)}


@handler("Gun/eatGunIndex")
def gun_eat_gun_index(uid, req):
    """强化面板打开时向服务器要「上限值」（RequestGetGunMaxValue → Gun/eatGunIndex，
    meta 95862 路由偏移 0x620）。响应四键逐项 Contains 守卫（meta 95863），缺键
    客户端保留本地计算值——服务端不发键（实机 M327 面板 13/8/8/39 即客户端本地
    公式值，与 Gun.UpdateData 公式吻合）。"""
    return {}


@handler("Gun/eatGun")
def gun_eat_gun(uid, req):
    """人形强化（喂食）。请求 {gun_with_user_id,item9_num,food:[实例id]}；
    响应**必含**四键 {pow,hit,dodge,rate}（该枪新的强化值；FeedController::
    RequestEatGunHandle meta 79224 直接 get_Item，缺键会抛 KeyNotFound）。

    506 的 gun_grow_M/N 只参与四维计算。成功消耗素材与 item 9，
    写 gun_exp/gun_level。拒单中断 mutate，避免回调扣料和成就后置。"""
    class _FeedReject(Exception):
        pass

    if not isinstance(req, dict):
        return {"_feed_error": "no-gun"}
    gun_key = str(req.get("gun_with_user_id") or "")
    try:
        capsule_num = int(str(req.get("item9_num", 0)))
    except (TypeError, ValueError):
        return {"_feed_error": "invalid-capsule"}
    if capsule_num < 0:
        return {"_feed_error": "invalid-capsule"}
    food = req.get("food") or []
    if not isinstance(food, list):
        food = []

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            raise _FeedReject("no-gun")
        # item 9（增幅胶囊）持有量守卫：不足**整单拒绝**，绝不写负库存
        if capsule_num > _item_num(d, 9):
            raise _FeedReject("no-item9")
        food_rows = []
        for fid in food:
            row = _gun_row_by_id(d, str(fid))
            if row is None or row is gun:
                continue
            if str(row.get("is_locked") or "0") not in ("", "0"):
                continue
            if str(row.get("team_id") or "0") not in ("", "0"):
                continue
            if row not in food_rows:
                food_rows.append(row)
        if not food_rows and not capsule_num:
            raise _FeedReject("no-food")
        gains = _feed_gains(food_rows)
        if capsule_num > 0:
            # 胶囊每粒 +1/维（FeedValueCompute：min(粒数, 缺口) 逐维；服务端
            # 不知道客户端本地上限，按 200/维兜底，客户端 UI 自己会限流）
            for key in GUN_FEED_KEYS:
                gains[key] = gains.get(key, 0) + min(capsule_num, 200)
        # 升级可能切换到 100 级后的成长参数。四项上限都算出来后才写回和扣料。
        preview = dict(gun)
        added = _advance_gun_exp(preview, sum(_gun_exp_value(r) for r in food_rows))
        out = {}
        for key, cur in _gun_feed_stats(gun).items():
            ceiling = _gun_growth_cap(preview, key)
            if ceiling is None:
                raise _FeedReject("invalid-growth")
            new = max(cur, min(ceiling, cur + gains.get(key, 0)))
            preview[key] = str(new)
            out[key] = new
        levels = int(preview.get("gun_level") or 1) - int(gun.get("gun_level") or 1)
        gun.update(preview)
        if levels > 0:
            _rb_tick(d, "gun_level_up_count", n=levels)
        rows = d.setdefault("gun_with_user_info", [])
        for row in food_rows:
            for i in range(1, 5):
                eq = str(row.get("equip%d" % i) or "0")
                if eq not in ("", "0"):
                    _equip_unbind(d, eq, row.get("id"))
                    row["equip%d" % i] = "0"
            rows.remove(row)
        if capsule_num > 0:
            state.add_item(d, 9, -capsule_num)
        # 强化经验：被吃人形累计 exp 折算 → gun_exp/gun_level（按 120 级封顶）
        # 任务进度：`eat` = 喂食/人形强化（bingo 的 eat_gun「进行 N 次人形
        # 强化」/ carnival_goto_page_info 的 eat → Factory-2 强化页）；
        # `upgrade_value` 是 5188 identity 9 的 type（mission_type=3 强化组，
        # 同一组里还有 adjust_equip / upgrade_equip），语义就是「强化数值」，
        # 与这里加四维/经验的落账点一致。
        # `upgrade` **不在这里记**——carnival_task_info 与 bingo 的 upgrade
        # 都写作「技能升级」，由技能训练落账处记（见 _apply_gun_skill_act）。
        # _ticked_keys 按单次调用的第一条字符串统计，两项分开记。
        _quest_tick(d, "eat")
        _quest_tick(d, "upgrade_value")
        return out, added, gun["gun_level"]

    note = "Gun/eatGun gun=%s food=%d capsule=%d" % (gun_key, len(food), capsule_num)
    try:
        stats, added, level = state.mutate(apply, note)
    except _FeedReject as exc:
        return {"_feed_error": str(exc)}
    state.log_note("%s -> add_exp=%s lv=%s" % (note, added, level))
    return stats


@handler("Gun/retireGun")
def gun_retire(uid, req):
    """资源回收（拆解）。请求是**裸 JSON 数组** [实例id,...]（实抓
    mission_bodies.log:12394 10:49:39 `[551268231]`）；也兼容 {"gun_ids":[...]}。
    响应明文 ack []（RetireController::RequestRetireGunHandle meta 79386 /
    VA 0x289333c 在 0x28933e0 调 WWW::get_text → CheckONE，不解析响应体）。

    返还（契约「批次1-3」deviation 修正后）：
      · 四资源 = 5005 retire 列 16-19 **原值**（不乘星级倍率，见 _gun_retire_refund）；
      · 核心 = game_config gun_disassembly 第 (rank-1) 项（见 _gun_retire_core），
        写进 `user_info.core` —— 契约写的是「item 10 核心」，但同批次的
        「三改」契约已定案「核心 = user_info.core，L1 与官方样本都没有 item 10
        行」（实机心智升级面板「核心 9170」== l1.json user_info.core），
        故与 _mindupdate_have/_mindupdate_take 保持同一口径。
    锁定（is_locked=1）/在队（team_id!=0）人形跳过并留痕；行移除前先把该枪的
    四件装备解绑回仓库。
    """
    ids = req if isinstance(req, list) else (req.get("gun_ids") or [])
    if not isinstance(ids, list):
        ids = []

    def apply(d):
        rows = d.setdefault("gun_with_user_info", [])
        total = {}
        total_core = 0
        removed = 0
        for gid in ids:
            row = _gun_row_by_id(d, str(gid))
            if row is None:
                continue
            if str(row.get("is_locked") or "0") not in ("", "0"):
                state.log_note("Gun/retireGun 跳过锁定 %s" % gid)
                continue
            if str(row.get("team_id") or "0") not in ("", "0"):
                state.log_note("Gun/retireGun 跳过在队 %s" % gid)
                continue
            star = _gun_rank_of(row.get("gun_id"))
            refund = _gun_retire_refund(row.get("gun_id"))
            for k, v in refund.items():
                total[k] = total.get(k, 0) + v
            total_core += _gun_retire_core(star)
            for i in range(1, 5):
                eq = str(row.get("equip%d" % i) or "0")
                if eq not in ("", "0"):
                    _equip_unbind(d, eq, row.get("id"))
                    row["equip%d" % i] = "0"
            rows.remove(row)
            removed += 1
        if total:
            state.add_wallet(d, **total)
        if total_core:
            state.add_res(d, core=total_core)
        if removed:
            # retire_gun 是 41 键里的历史键，5188/5189 两张表都没有任何行引用
            # 它（对比 _quest_type_keys(5188/5189) 全集）；每日任务 identity=8
            # 的 type 是 **recycle**（「资源回收」=拆解）。两个都记：recycle 让
            # 任务真正前进，retire_gun 保持旧口径不倒退。
            _quest_tick(d, "retire_gun", "recycle", n=removed)
        return "removed=%d %s core=%d" % (removed, total, total_core)

    res = state.mutate(apply, "Gun/retireGun %s" % ids)
    state.log_note("Gun/retireGun -> %s" % res)
    return []


@handler("Gun/mindupdate")
def gun_mindupdate(uid, req):
    """人形改造（三改）。请求 {gun_with_user_id}（实抓 requests.log:138843-138845
    `req='{"gun_with_user_id":246003530}'`；反汇编 RequestGunMindupdate::Request
    meta 95296 / VA 0x2e9a39c 只有这一个键）。

    响应根三键（反汇编 RequestGunMindupdate::SuccessJsonHandleData meta 95297 /
    VA 0x2e9a5d8）：
      · `prize_info` —— 0x2e9aa40 `get_Item(root,'prize_info')` **无 Contains
        守卫** → 0x2e9aa68 `Package::.ctor` → 0x2e9aaa8
        `Package::GetPackage(pkg,'mindupdate',…)`（'mindupdate' 只是 GetPackage
        的参数，**不是**根键）。缺这个键客户端拿 null 进 Package::.ctor。
        包内容：GetPackage 本体是 XLua 委托、真身 Lua 加密，「三改发什么奖」
        静态定不下来 → 给结构合法的空包（_empty_package()，Package::.ctor 读的
        8 个数组键齐），三改发的专属装备行塞进 `equips` 键——**这是推断**
        （同族做法见 sangvis_gasha_draw 把收归单位塞 sangvis_list，handlers.py
        里 `_grant_package` 的 equip 分支也是整行数组口径）：客户端随后按
        equip_load 的实例 id 查表（0x2e9abe4），查不到只打 NDebug
        「专属装备获取失败，不存在的id：」（cell 0x7a020690）不抛，所以猜错
        只是不发装备，不会更差。
      · `equip_load` —— `{"1":装备实例id,"2":…,"3":…}`，值 = **equip_with_user_info
        的键（实例 id，Long）**。客户端 slot 循环 i=1..3 逐槽
        `Contains(equip_load, i.ToString())`（0x2e9ab28）→ get_Long(0x2e9abc4)
        → 装备查表 → `Equip::TakeUpToGun(equip,gun,slot)`(0x2e9b0f4)；缺键合法。
        旧实现给的是 `_new_equip_row` 的行 dict（键 id/equip_id/…），
        `Contains(equip_load,"1")` 对行 dict 恒假 → 循环整体跳过、装备永远装不上。
      · `adjutant_skin_item` —— 可选键（0x2e9aeb8 Contains 守卫，不成立直接
        ret 0x2e9b010）。本服务端不发副官皮肤道具，故不回该键。
      另外旧的 `mindupdate` 键客户端不读（mod 等级是它本地置的，
      0x2e9a6b4-0x2e9a760），保留无害。

    料（rules①）：5005 `mindupdate_consume`（列 52）第 N 档 "10:x,45:y"，
    10=核心 → user_info.core，45=记忆碎片 → item_with_user_info；查表前 gun_id
    规范化（MOD 变体行该列为空串）。等级门槛用 game_config
    mindupdate_condition 第 N 档的等级（经验那一项契约未定，服务端不看）。
    改造后 `gun_id` 换 MOD 变体（20000+原id，官方样本 44/44 如此，
    game_config gun_mindupdate_indexs=20000；5005 的 MOD 行有独立
    skill1/skill2=8xxxxx，不换则 MOD 技能永不生效）。
    """
    gun_key = str(req.get("gun_with_user_id") or "")

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            return None
        try:
            cur_mod = int(gun.get("if_modification") or 0)
        except (TypeError, ValueError):
            cur_mod = 0
        if cur_mod >= 3:
            state.log_note("Gun/mindupdate 已三改 gun=%s" % gun_key)
            return "full"
        nxt = cur_mod + 1
        base = _mindupdate_base_id(gun.get("gun_id"))
        cost = _mindupdate_cost(base, nxt)
        need_lv, _need_exp = _mindupdate_level_req(nxt)
        try:
            gun_level = int(gun.get("gun_level") or 0)
        except (TypeError, ValueError):
            gun_level = 0
        if need_lv and gun_level < need_lv:
            state.log_note("Gun/mindupdate 等级不足 gun=%s lv=%s<%s"
                           % (gun_key, gun_level, need_lv))
            return "no-level"
        for iid, num in sorted(cost.items()):
            have = _mindupdate_have(d, iid)
            if have < num:
                state.log_note("Gun/mindupdate 材料不足 gun=%s item=%s need=%d have=%d"
                               % (gun_key, iid, num, have))
                return "no-item"
        for iid, num in sorted(cost.items()):
            _mindupdate_take(d, iid, num)
        previous_hp = _gun_max_hp(gun)
        gun["if_modification"] = str(nxt)
        idx = _game_config_int("gun_mindupdate_indexs", MINDUPDATE_IDX)
        if base and idx > 0:
            gun["gun_id"] = str(idx + base)
            _adjust_gun_hp(gun, previous_hp)
        # MOD3 专属装备：5038（obtain_ids 列 51 含 "3" 且 fit_guns 列 36 命中该枪
        # 或它的 MOD id，见 _exclusive_equip_id）。表缺失 → 0 → 不发。
        equip_row = None
        used_slot = 0
        if nxt >= 3:
            eid = _exclusive_equip_id(base)
            slot = _first_free_equip_slot(gun)
            if eid and slot:
                equip_row = _new_equip_row(d, eid)
                equip_row["gun_with_user_id"] = gun_key
                gun["equip%d" % slot] = equip_row["id"]
                used_slot = slot
            else:
                state.log_note("Gun/mindupdate 未发专属装备 gun=%s eid=%s slot=%s"
                               % (gun_key, eid, slot))
        return {"level": nxt, "equip": equip_row, "slot": used_slot}

    res = state.mutate(apply, "Gun/mindupdate gun=%s" % gun_key)
    # prize_info **必须无条件在**（客户端无 Contains 守卫，取不到 null 就进
    # Package::.ctor）；失败路径也给合法空包。
    out = {"prize_info": _empty_package(), "mindupdate": 0}
    if isinstance(res, dict):
        out["mindupdate"] = res.get("level", 0)
        row = res.get("equip")
        slot = int(res.get("slot") or 0)
        if row and slot:
            pkg = out["prize_info"]
            pkg["equips"] = [row]
            out["equip_load"] = {"%d" % slot: int(row.get("id") or 0)}
    return out


class _GiftReject(Exception):
    """state.mutate 在回调返回 None 时也会保存，拒单须中断事务。"""


def _gift_favor_gain(row, add):
    # 506 Gun.get_currentMaxFavor (0x2c2760c)。旧档 favor_toplimit 可能被契约直接翻倍。
    if add <= 0:
        return 0
    if not _fi_int(row.get("soul_bond")):
        cap = _game_config_int("favor_toplimit", 1000000)
    elif _fi_int(row.get("if_modification")) == 3:
        cap = _game_config_int("favor_mindupdate_toplimit", 2000000)
    else:
        cap = _game_config_int("favor_soulbind_toplimit", 1500000)
    return max(0, min(add, cap - _fi_int(row.get("favor"))))


def _book_target(rows, key):
    """重装和妖精的实例行。不能以 squad_id / fairy_id 代替行 id。"""
    if isinstance(rows, dict):
        rows = (rows.get(str(key)),)
    elif not isinstance(rows, list):
        return None
    return next((r for r in rows if isinstance(r, dict) and str(r.get("id")) == str(key)), None)


def _gift_to_fairy(d, req):
    # fairy 在导入时也依赖 factory，等到请求到达后再取等级函数。
    from .fairy import FAIRY_LV_MAX, _fairy_exp_cap, _fairy_lv_by_exp
    from .shop import _positive_count

    try:
        key = _positive_count(req.get("fairy_with_user_id"))
        item = _positive_count(req.get("item_id"))
        num = _positive_count(req.get("num"))
    except ValueError:
        raise _GiftReject from None
    row = _book_target(d.get("fairy_with_user_info"), key)
    vals = _gift_row_vals(item)
    # 506 CommonGiftListController 的妖精筛选掩码为 8，即仅 type=3。
    if row is None or not vals or vals[1] <= 0 or _gift_row_type(item) != 3:
        raise _GiftReject
    exp = _fi_int(row.get("fairy_exp"), -1)
    lv = _fi_int(row.get("fairy_lv"))
    cap = _fairy_exp_cap()
    per = vals[1]
    if (not 1 <= lv < FAIRY_LV_MAX or not 0 <= exp < cap
            or num > (cap - exp + per - 1) // per
            or _fairy_lv_by_exp(cap) != FAIRY_LV_MAX):
        raise _GiftReject
    total = min(cap, exp + num * per)
    if not _gift_consume(d, item, num):
        raise _GiftReject
    row["fairy_exp"] = str(total)
    row["fairy_lv"] = str(max(lv, _fairy_lv_by_exp(total)))
    _quest_tick(d, "gift")
    # 506 成功回调按请求自行扣礼物、加经验，不能再回人形的同步字段。
    return {}


@handler("Dorm/giftToGun")
def dorm_gift_to_gun(uid, req):
    """送礼好感/经验（17:27 实抓 {item_id, gun_with_user_id, num, new}）。
    5087 favor 列 × num 按实际可得好感入账；
    普通人形的经验礼物（5087 type=3 且 exp>0）再加 exp 列 × num，
    按等级上限封顶。铁血磁盘走独立入口。

    客户端契约（RequestGiveGiftToGun::SuccessJsonHandleData, VA 0x2e96a18）：
      · 客户端先**无条件**本地扣礼物（Gift::GetGift(-num)），不看响应；
      · 之后只有当响应**同时**含顶层 "gun_with_user_id" 与 "gun_exp" 时，
        才按 gun_with_user_id（JsonData.get_Long）定位人形、把 gun_exp
        （JsonData.get_Int）交给 Gun::set_experience，再比较 get_level()
        是否变化来决定 set_levelUp(1)。缺任一键直接返回 → 经验条/等级不刷新
        （存档已入账，重登才看得到）。
      · Gun::set_experience（VA 0x2c28e44）是**绝对总经验赋值**
        （min(参数, 等级上限累计经验) 后 set_level），所以本端点下发的
        gun_exp 必须是**入账后的累计总经验**；发本次增量会让有经验的人形
        经验条显示回退。
      · 因此：本次礼物 exp>0 且确实入账时，响应顶层补
        "gun_with_user_id"=人形实例 id 与 "gun_exp"=入账后总经验，两值都取
        state.mutate 成功之后 reload 存档里同一把枪的最新行；exp==0 的普通
        /皮肤礼物响应保持原样（不加这两键）。

    G-S5 加固（2026-10-12 复核）：
      · 参数解析包 try/except，脏参数（item_id='abc'、num='1.5'）回 {"status": 0}
        而不是 ValueError→HTTP 500；num<1 也拒绝（旧代码 max(1,·) 会把 num=0 当 1）；
      · 未知道具（5087 无该行）拒绝，不再静默成功；
      · **先扣库存再加好感**，库存不足/无 gift 行 → 回 {"status": 0} 且零改动
        （旧代码把库存写成负数、或行缺失时白送好感）；
      · 无有效收益时拒单。网关将 status=0 转成 error:202，跳过本地扣减。
      · 皮肤礼物（5087.skin>0）：客户端本地加 GunSkin；服务端同事务持久化
        （未拥有 → add_skin；已拥有 → 黑卡本体 +1），否则重登回退。"""
    if not isinstance(req, dict) or ("fairy_with_user_id" in req) == ("gun_with_user_id" in req):
        return {"status": 0}
    if "fairy_with_user_id" in req:
        try:
            return state.mutate(lambda d: _gift_to_fairy(d, req), "Dorm/giftToGun fairy")
        except _GiftReject:
            return {"status": 0}

    try:
        item_id = int(req.get("item_id") or 0)
        raw_num = req.get("num")
        num = 1 if raw_num in (None, "") else int(raw_num)
    except (TypeError, ValueError):
        return {"status": 0}
    if num < 1:
        return {"status": 0}
    gun_key = str(req.get("gun_with_user_id") or "")
    # 普通人形不消耗铁血磁盘，后者由 train.py 单独处理。
    vals = _gift_row_vals(item_id)
    if vals is None:
        return {"status": 0}
    favor, gift_exp = vals
    if gift_exp > 0 and _gift_row_type(item_id) != 3:
        return {"status": 0}
    add = favor * num
    gift_xp = gift_exp * num
    skin = _gift_skin(item_id)

    def apply(d):
        gun = _gun_row_by_id(d, gun_key)
        if gun is None:
            raise _GiftReject
        gain = _gift_favor_gain(gun, add)
        # 有好感或皮肤收益时不要求经验也能入账。
        if not (gain or skin or _advance_gun_exp(dict(gun), gift_xp)):
            raise _GiftReject
        if not _gift_consume(d, item_id, num):
            raise _GiftReject
        credited = _advance_gun_exp(gun, gift_xp, d) if gift_xp > 0 else 0
        if gain:
            gun["favor"] = str(_fi_int(gun.get("favor")) + gain)
        if skin:
            # 5087.skin 的解锁/补偿由客户端本地完成（0x2629b24 的列表谓词：
            # 已拥有 → blackCardExchange+1；未拥有 → 加 GunSkin）。服务端必须
            # 落同一结果，否则重登皮肤消失/黑卡数回退（INDEX_SKIN_CONTRACT
            # §7.3 第 4 条）。已拥有时补的是黑卡本体（道具 43），镜像
            # user_info.blackCardExchange 随之 +1。
            skins = d.get("skin_with_user_info")
            if isinstance(skins, dict) and str(skin) in skins:
                state.add_item(d, ITEM_SKIN_EXCHANGE, 1)
                _sync_blackcard_mirror(d)
            else:
                state.add_skin(d, skin)
        # 任务进度：5188 identity=21「赠送 N 次礼物」（type=gift, count=1）。
        # num 是个数，任务按次记。
        _quest_tick(d, "gift")
        return gun, credited, gain

    try:
        gun, credited, gain = state.mutate(
            apply, "Dorm/giftToGun gun=%s item=%d num=%d" % (gun_key, item_id, num))
    except _GiftReject:
        return {"status": 0}
    d = state.load()
    resp = {"gun_with_user_info": d.get("gun_with_user_info", []),
            "gift_with_user_info": d.get("gift_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "user_info": state.ui(d)}
    # 与原生顶层经验字段并存。热补丁按最终绝对值同步，不能再次累加。
    resp.update({
        "all_favorup_gun": [{"gun_with_user_id": int(gun_key),
                             "favor_afteradd": int(gun.get("favor") or 0)}],
        "add_favor": gain,
        "gf_gift_after": {
            "gun_with_user_id": int(gun_key),
            "gun_level": int(gun.get("gun_level") or 1),
            "gun_exp": int(gun.get("gun_exp") or 0),
            "favor": int(gun.get("favor") or 0),
            "life": int(gun.get("life") or 0),
            "max_life": int(gun.get("max_hp") or gun.get("maxLife") or gun.get("life") or 0),
        },
    })
    if gift_xp > 0 and credited:
        # 客户端契约：顶层两键（缺任一键就不刷新经验/等级）。gun_exp 必须是
        # 入账后的**累计总经验**（Gun::set_experience 是绝对赋值），所以从
        # mutate 之后 reload 的存档里取同一把枪的最新行。
        # 用字典字面量整块带上两键（发布门禁按字典字面量检查响应键；语义不变：
        # 只有本次 exp>0 且确实入账、且能找到该枪行时才加）。
        row = _gun_row_by_id(d, gun_key)
        if row is not None:
            resp.update({"gun_with_user_id": int(row.get("id")),
                         "gun_exp": int(row.get("gun_exp") or 0)})
    return resp


# 同一进程内，拒单的临时家具也已占用客户端实例 ID。只在 state._lock 内更新。
_skin_gift_furniture_seq = 0


@handler("Dorm/skinToGun")
def dorm_skin_to_gun(uid, req):
    """皮肤礼物赠送（2026-10-28 实抓 {"item_id":11602,
    "gun_with_user_id":203399536,"num":1}；请求体三键 item_id/
    gun_with_user_id/num 由 RequestSendGift.Request 0x2629224-0x262934c
    逐键写出，端点字面量 0x2629384 `ldr [x9,#0x8b0]`='Dorm/skinToGun'）。

    `Dorm/skinToGun` 是客户端字符串表里的真实端点：送礼面板对“装扮礼物”
    走这条，普通礼物才走 Dorm/giftToGun。

    U04 白屏机理（二进制复核 2026-10-31，替代旧“取不到 gun_with_user_info
    抛 NRE”的错口径 —— SuccessJsonHandleData 根本不读 gun_with_user_info）：
    RequestSendGift.SuccessJsonHandleData(0x2629434) 读响应四键 ——
      · adjutant_skin_item（可选，0x26294d4 Contains 缺省跳过）；
      · skin_add_favor（0x26296b4，仅当按 gun_with_user_id 查到枪时累加）；
      · dorm_with_user_id（0x7b283e0 槽，0x262974c）→ 新 Furniture 实例 id；
      · furniture_id（0x7ab2278 槽，0x26297a0）→ 静态家具 id；
    然后 Furniture::get_info(furniture_id)（0x26297cc）。两个 id 键缺了都按
    0 解析（本包 LitJson 缺键 get_Item 非空、get_Int 得 0，不 NRE）；
    get_info(0) 失败打两遍「家具静态信息不存在!!」后，错误分支里二次
    get_info 判空在 0x2629858 抛 NRE（crashlog.txt:13657-13670，
    2026-10-28 15:18:01 与 2026-10-30 18:26:43 两块，正是 U04 白屏点；
    响应补 0 也不行，furniture_id 必须是 5015 家具表里存在的 id）。
    所以本端点**所有**返回（含 {"status":0} 失败档）都带一对合法的
    (dorm_with_user_id, furniture_id)。失败只借用静态家具 ID，
    实例 ID 必须新分配（0x262998c 的 Add 早于图鉴 Contains）。

    语义与 giftToGun 的 skin 分支相同（INDEX_SKIN_CONTRACT §7.3）：
      · 5087 必须存在该行（否则不知道要解锁什么皮肤，拒绝）；
      · 先扣 gift_with_user_info 库存（不足/缺行 → {"status":0}，零改动）；
      · favor += 5087.favor × num（装扮礼物 favor 列通常为 0，照常累加）；
      · 5087.skin 未拥有 → add_skin；已拥有 → 黑卡本体 +1。
    另按 5087.poster（列 8）发海报家具（876/890 个皮肤礼物行都绑定一个
    5015 内的有效家具 id）：每次赠送都**新分配实例 id** 入
    furniture_with_user_info（收纳库，dorm=0/-1,-1）并刷新图鉴；
    poster=0 的 14 行（礼物 201-214）退回玩家第一件已有家具的静态 id，
    实例仍新发。dorm_with_user_id 的官方语义无离线实抓佐证，这里按客户端
    本地建 Furniture(+0x10=实例 id,+0x18=静态 id) 再 Add 进 tBaseDatas 的
    用法对齐（Add 按实例 id 去重，旧实例 id 会抛「数据中存在重复id！」
    白屏，见上）；皮肤到账是本事务 add_skin 落的，家具只是海报赠品。
    """
    global _skin_gift_furniture_seq

    if not isinstance(req, dict):
        req = {}
    raw_item = req.get("item_id")
    raw_num = req.get("num")
    if raw_num in (None, ""):
        raw_num = 1
    # 兼容整数字符串，避免 int(1.5) 或 int(True) 误扣一个礼物。
    item_id = _fi_int(raw_item) if type(raw_item) in (int, str) else 0
    num = _fi_int(raw_num) if type(raw_num) in (int, str) else 0
    gun_key = str(req.get("gun_with_user_id") or "")
    favor = _gift_favor(item_id) if item_id > 0 and num > 0 else None
    skin = _gift_skin(item_id) if favor is not None else 0
    poster = _gift_poster_furniture(item_id) if skin else 0

    # mutate 在回调返回 None 时仍保存。用同一把可重入锁，仅成功写一次，
    # 响应也取这次事务的快照，避免解锁后重读到下一笔赠礼。
    with state._lock:
        try:
            d = state.load()
        except (OSError, ValueError):
            if skin:
                raise
            d = {}
        gun = _gun_row_by_id(d, gun_key) if skin else None
        accepted = gun is not None and _gift_consume(d, item_id, num)
        rows = d.get("furniture_with_user_info")
        if not isinstance(rows, list):
            rows = []
        static_fid = poster if accepted else 0
        last_id = max(_skin_gift_furniture_seq, _fi_int(d.get("furniture_id_seq")))
        for r in rows:
            if not isinstance(r, dict):
                continue
            last_id = max(last_id, _fi_int(r.get("id")))
            if static_fid <= 0:
                static_fid = _fi_int(r.get("furniture_id"))
        if static_fid <= 0:
            static_fid = 101
        next_id = last_id + 1
        _skin_gift_furniture_seq = next_id
        if not accepted:
            return {"status": 0, "dorm_with_user_id": next_id, "furniture_id": static_fid}

        add = favor * num
        if add:
            _favor_add(gun, add)
        skins = d.get("skin_with_user_info")
        if isinstance(skins, dict) and str(skin) in skins:
            state.add_item(d, ITEM_SKIN_EXCHANGE, 1)
            _sync_blackcard_mirror(d)
        else:
            state.add_skin(d, skin)
        d["furniture_with_user_info"] = rows
        rows.append({"id": str(next_id), "dorm": "0", "x": -1, "y": -1,
                     "furniture_id": str(static_fid)})
        d["furniture_id_seq"] = next_id
        _refresh_dorm_meta(d)
        state.save(d, "Dorm/skinToGun gun=%s item=%d num=%d skin=%d"
                   % (gun_key, item_id, num, skin))
    return {"gun_with_user_info": d.get("gun_with_user_info", []),
            "gift_with_user_info": d.get("gift_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "skin_with_user_info": d.get("skin_with_user_info", {}),
            "user_info": state.ui(d),
            "all_favorup_gun": [{"gun_with_user_id": int(gun_key),
                                  "favor_afteradd": int(gun.get("favor") or 0)}],
            "add_favor": int(add),
            "gf_gift_after": {"gun_with_user_id": int(gun_key),
                              "gun_level": int(gun.get("gun_level") or 1),
                              "gun_exp": int(gun.get("gun_exp") or 0),
                              "favor": int(gun.get("favor") or 0),
                              "life": int(gun.get("life") or 0),
                              "max_life": int(gun.get("life") or 0)},
            "dorm_with_user_id": next_id,
            "furniture_id": static_fid}
