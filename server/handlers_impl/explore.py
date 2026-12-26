"""营地/咖啡厅/小游戏域 handlers —— 原样自 server/handlers.py 搬运（分节 2665-3176 咖啡厅/特效/卡琳娜/每日答谢、3177-3611 验收修复（2026-10-14）、3612-3674 咖啡厅笔记薄、4740-6280 前进营地（Explore，含 5140 优势名单池子段）、34383-34426 兵棋 FlightChess（问题 6）、34427-34948 兵棋（Chess）、40548-41083 战争剧场（Theater）。段内混入的 3675-3929 活动抽奖/信件段归 activity、兵棋段中间的「预设与纪录」段属编队预设域，留在原文件未搬；_game_config_int 与 _package 四件套（_package/_merge_package/_grant_package/_prize_package）及其专属辅助 _scale_package/_uniform_ids_of/_prize_all_row/_int_csv/_fairy_reward_entries/_parse_fairy_reward/_uniform_ids 按总规则上提 .common，此处只 import 不带定义）。"""
import json
import os
import time

import state

from .common import l1, stc, handler, _package, _grant_package, _prize_package, _merge_package, _item_chunks, _save_mails, mails_content, _stc_objs, _quest_tick, _game_config_int, _game_config_str, _item_num, _PKG_KEYS, _PKG_LIST_KEYS, _ensure_plain_ack, _req_int, MAIL_FILE


# ---------------------------------------------------------------- 咖啡厅 / 特效 / 卡琳娜 / 每日答谢
#
# 契约（2026-10-13 侦察 + 本轮补证；方法体加密的都是运行中按页 dump 后反汇编）：
#   · Dorm/coffeeshop_unlock_list ← RequestGetUnlockedComicPVList（meta 95336-95338）：
#     请求 {user_id,id,type}（实测 logs/requests.log:130263/130272），响应读
#     'comic'/'pv' 两个数组（SuccessJsonHandleData VA 0x2e95bf0，keyscan 实证）。
#   · Dorm/coffeeshop_unlock ← RequestUnlockComicPV（meta 95339-95341）：type
#     1=comic / 2=pv —— find_callers 到唯一两处调用点：
#     DormMemoryLabelController::<OnClickComic>b__57_0（VA 0x38a493c, 0x38a498|w2=1）
#     与 <OnClickPV>b__58_0（VA 0x38a4ae8, 0x38a4b44|w2=2）。响应只读 'prize'
#     （Package::GetPackage(name='ComicPV')）。成本在客户端本地按 catchdata 行扣，
#     所以服务端必须**按同一行的 cost 扣同一件道具**（"506-600" → 道具 506 ×600；
#     道具表 5000 行 506 = code "Battery" = 电池，tables2/5000.json 实证）。
#   · Gun/onSpecialEffect ← RequestOnSpecialEffect::Request（meta 95573
#     VA 0x2ea53b4）：JsonWriter 写 'gun_with_user_id' + 'special_effect_id'；
#     Gun/offSpecialEffect ← meta 95576 只写 'gun_with_user_id'；
#     Sangvis/setSpecialEffect ← RequestSangvisOnSpecialEffect::Request
#     （meta 95664 VA 0x282b868）写 'sangvis_with_user_id' + 'special_effect'。
#     三个 SuccessHandleData 都是 WWW::get_text → CheckONE（0x2ea572c /
#     0x2ea5144 / 0x282bbc4）→ **明文 ack**，已登记 gfserver.PLAIN_ACK_ROUTES。
#   · 每日答谢邮件与卡琳娜都按**北京时间 04:00** 的游戏日切结算：
#     kalina_with_user_info={user_id,click_num,click_time,level,favor,last_favor,
#     skin,send_mail_time}（GameData::ReadUserInfo VA 0x210c6d4 实证）。
#     Dorm/kalinaFavor ← RequestClickKalina.SuccessHandleData（VA 0x27e9b1c）
#     **不读响应键**，只本地 favor+=oneClickValue、click_num+=1 → 服务端必须自己
#     记账；上限/增量取 game_config kalina_favor_n=5 / kalina_favor_click=5。
#     Dorm/kalinaFavorUpLevel ← RequestKalinaUpLevel::SuccessJsonHandleData
#     （VA 0x2e9e7a4）只读 'level'（Contains('level')→get_Int）。
#     等级阈值/skin = kalina_favor_info（lv6→skin 201、lv20→202、lv30→203 实证）。
#   · 邮件行 schema 照 samples.json 的 index_getmaillist（33 字段）；title/content
#     是语言键 "prize-1<id:07d>"/"prize-2<id:07d>"（现有 mail.json 行 id=11283 ↔
#     prize-10011283 同构实证）；type 用 1（MailType.other：列表可见集合含 1，
#     且 1 永不自动删除 —— Mail::predicateCommonMail/IsMailNeedDelete 位掩码实证）。

KALINA_DAY_BOUNDARY_HOUR = 4          # 北京时间 04:00（游戏日切）
# 「格琳娜的每日答谢礼物」的 **148 个** prize id（契约「批次3-15」rules①）。
# 取证：语言表 gfport/port/unity/GFPort/Assets/Resources/gfdata/ui_labels.txt
# （145,983 行，格式 分类<TAB>键<TAB>文本）里逐条抽 `prize-1<7位id>` 且文本 ==
# 「格琳娜的每日答谢礼物」→ 恰好 148 条，且**全部**落在 301-378（78 条，连续）
# 与 1011-1080（70 条，连续），无一条落在区间外（本次自跑：
# `awk -F'\t' '$3=="格琳娜的每日答谢礼物" && $1=="prize" {print $2}' <ui_labels>
#  | wc -l` → 148；且集合与 set(range(301,379))|set(range(1011,1081)) 完全相等）。
# 旧口径 DAILY_MAIL_POOL=(301,1080) 是「整区间随机」：prize_full 在 301..1080 里
# 有奖励内容的行约 728 个，其中约 580 个的标题**不是**这个礼包（例：同区间的
# 「每日特惠礼包」）→ 玩家会收到标题/正文名不副实的邮件。
DAILY_MAIL_POOL = frozenset(range(301, 379)) | frozenset(range(1011, 1081))
DAILY_MAIL_TYPE = "1"                 # MailType.other
# 注：每日答谢邮件（_daily_mail_row）自「批次3-15」起改用 start+24h（契约 rules④，
# 参考图「剩余17小时」与官方一致）；本常量仍供**另一种**邮件使用（handlers.py 里
# 另一处 mail 行），其口径是样本的远未来值。
DAILY_MAIL_END_TIME = "2100000000"    # 样本口径远未来；否则详情页弹「该邮件已过期」
DAILY_MAIL_TTL = 86400                # 每日答谢邮件的有效期 = 24h（start + 24h）
COFFEE_TABLES = {"comic": "coffeeshop_comic", "pv": "coffeeshop_pv"}
COFFEE_TYPES = {"1": "comic", "2": "pv"}


def _day_boundary(now=None, hour=KALINA_DAY_BOUNDARY_HOUR):
    """最近一次「北京时间 hour:00」的 UTC 时间戳（游戏日切界）。"""
    t = int(state.now() if now is None else now) + 8 * 3600 - hour * 3600
    return (t - (t % 86400)) - (8 * 3600 - hour * 3600)


def _kalina(d):
    k = d.get("kalina_with_user_info")
    if not isinstance(k, dict):
        k = d["kalina_with_user_info"] = {}
    return k


def _kalina_table():
    try:
        rows = stc("kalina_favor_info")
    except OSError:
        return []
    return rows if isinstance(rows, list) else []


def _kalina_apply_level(k):
    """按 kalina_favor_info 把 level/skin 推到当前 favor 应到的档位（幂等）。
    返回 (新 level, 是否变化)。客户端判定（Data::CanKalinaFavorLevelUp
    VA 0x21ac178 的 lambda）就是「minFavor ≤ favor 的最大档 > 当前 level」。"""
    favor = int(k.get("favor") or 0)
    cur = int(k.get("level") or 1)
    best, skin, best_favor = cur, None, None
    for r in _kalina_table():
        try:
            rl = int(r.get("level") or 0)
            rf = int(r.get("min_favor") or 0)
        except (TypeError, ValueError):
            continue
        if rf <= favor:
            if rl > best:
                best, best_favor = rl, rf
            sid = str(r.get("skin_id") or "0")
            if rl <= best and sid.isdigit() and int(sid) > 0:
                skin = int(sid)
    if best == cur:
        return cur, False
    k["level"] = str(best)
    if best_favor is not None:
        k["last_favor"] = str(best_favor)      # 仅展示用
    if skin:
        k["skin"] = str(skin)
    return best, True


def _daily_mail_boundary_ok(d, now):
    k = d.get("kalina_with_user_info") or {}
    return int(k.get("send_mail_time") or 0) >= _day_boundary(now)


def _prize_full_row(prize_id):
    """data/stc/prize_full.json 行（客户端 5079 全列投影，覆盖 301..1080 与
    咖啡厅 5001..5037；列名取客户端 Cmd.StcPrize 的字段序）。"""
    try:
        rows = stc("prize_full")
    except OSError:
        return None
    for r in rows if isinstance(rows, list) else []:
        if str(r.get("id")) == str(prize_id):
            return r
    return None


def _prize_full_package(row):
    """prize_full 行 → Package（键名与 Package::.ctor 读取的键同形）。"""
    p = _package()
    if not isinstance(row, dict):
        return p
    for k in ("user_exp", "mp", "ammo", "mre", "part", "core", "gem",
              "gem_pay", "skin", "bp_pay"):
        try:
            p[k] = int(row.get(k) or 0)
        except (TypeError, ValueError):
            p[k] = 0
    for k in ("item_ids", "gift", "equip_ids", "coins", "fairy_ids", "chip",
              "sangvis", "commander_uniform"):
        v = row.get(k)
        p[k] = "" if v in (None, "0") else str(v)
    gid = str(row.get("gun_id") or "0")
    if gid.isdigit() and int(gid) > 0:
        p["gun_id"] = [int(gid)]
    fur = [int(x) for x in str(row.get("furniture") or "").split(",")
           if x.strip().isdigit()]
    if fur:
        p["furniture"] = fur
    return p


def _daily_mail_prize():
    """从 DAILY_MAIL_POOL（148 个「每日答谢礼物」id）里随机取一个**有奖励内容**的
    （空行跳过，返回 None 表示池空）。

    旧口径按 (301,1080) 整区间随机 → 约 580/728 的命中标题不是这个礼包
    （契约「批次3-15」deviation①）；现在只在这 148 个里取。这 148 个实测在
    prize_full 里**全部有奖励内容**（148/148），所以下面的过滤只是防御。

    **deviation②（按卡琳娜好感等级取档）有意未落地**——契约自己的 blocker①②
    把它标为不可自证并明确要求「请以参考图或官方数据确认后再落地」：
      · 客户端**没有**任何「等级→奖励」逻辑（metadata 无相关方法/类型，250 张
        客户端表无映射表），官方样本也没有每日答谢邮件 → 「8 档」推不出来；
      · 契约给出的候选映射 `档位 = ceil(level × 8 / 30)`（钳 1..8，level27→8）
        是**推定**，且 15 条阶梯的长度 15/8/8/8/8/8/7/4/4/8/15/12/18/15/10 互不
        相同，凑不出统一 8 档 —— 换句话说连「8」这个数都还没有证据；
      · 「档内取哪个 id」契约也标为未定义（需需求方定）。
    所以现在仍是**在 148 个里均匀随机**。要落地必须先拿到档位映射与档内选法；
    **不要**直接照抄上面那条 ceil 公式就完事（它未经证实，且 8 档会在第 8 档
    撞上只有 7/4/4 步的阶梯 356-362、363-366、367-370）。
    """
    import random
    try:
        rows = stc("prize_full")
    except OSError:
        rows = []
    cand = []
    for r in rows if isinstance(rows, list) else []:
        try:
            pid = int(r.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if pid not in DAILY_MAIL_POOL:
            continue
        p = _prize_full_package(r)
        if any(p[k] for k in ("mp", "ammo", "mre", "part", "core", "gem",
                              "gem_pay", "item_ids", "gift", "equip_ids", "coins",
                              "furniture", "skin", "fairy_ids", "chip",
                              "sangvis", "gun_id")):
            cand.append(pid)
    return random.choice(cand) if cand else None


def _daily_mail_row(prize_id, uid, now, mails):
    """每日答谢邮件行（33 字段，键名/类型照 samples.json 的 index_getmaillist）。"""
    pkg = _prize_full_package(_prize_full_row(prize_id))
    nid = 1
    for m in mails:
        try:
            nid = max(nid, int(m.get("id") or 0) + 1)
        except (TypeError, ValueError):
            pass
    return {
        "id": str(nid), "user_id": str(uid), "type": DAILY_MAIL_TYPE,
        "sub_id": "0",
        "user_exp": str(pkg["user_exp"]), "mp": str(pkg["mp"]),
        "ammo": str(pkg["ammo"]), "mre": str(pkg["mre"]),
        "part": str(pkg["part"]), "core": str(pkg["core"]),
        "gem": str(pkg["gem"]), "gem_pay": str(pkg["gem_pay"]),
        "gun_id": ",".join(str(g) for g in (pkg["gun_id"] or [])),
        "sangvis": pkg["sangvis"], "fairy_ids": pkg["fairy_ids"],
        "item_ids": pkg["item_ids"], "equip_ids": pkg["equip_ids"],
        "furniture": ",".join(str(f) for f in _furniture_ids_of(
            pkg["furniture"])),
        "gift": pkg["gift"], "coins": pkg["coins"],
        "skin": str(pkg["skin"]),
        "commander_uniform": pkg["commander_uniform"],
        "vehicle_component": "", "bp_pay": str(pkg["bp_pay"]),
        "chip": pkg["chip"],
        "title": "prize-1%07d" % int(prize_id),
        "content": "prize-2%07d" % int(prize_id),
        "code": "", "start_time": str(int(now)),
        # end_time = start + 24h（契约「批次3-15」rules④：参考图显示官方邮件就是
        # 24h 窗口「剩余17小时」，与 start+24h 自洽；官方样本里的 2100000000 只是
        # 该样本的快照值）。注意 handlers.py:DAILY_MAIL_END_TIME 的旧注释
        # 「否则详情页弹『该邮件已过期』」——那条讲的是别用**已过去**的 end_time，
        # 本处给的是未来 24h。
        "end_time": str(int(now) + DAILY_MAIL_TTL),
        "if_read": "0", "if_received": "0", "remark": "", "if_locked": 0,
    }


def settle_daily_mail(d):
    """格琳娜的每日答谢邮件（幂等）：send_mail_time 过了 04:00 界 → 插一封并推进。
    一天最多一封；领取/去重仍走邮件自身的 if_received 机制。返回发出封数。"""
    now = state.now()
    if _daily_mail_boundary_ok(d, now):
        return 0
    mails = mails_content()
    pid = _daily_mail_prize()
    if pid is None:
        return 0
    mails.append(_daily_mail_row(pid, state.ui(d).get("id"), now, mails))
    _kalina(d)["send_mail_time"] = str(_day_boundary(now))
    return 1


def settle_daily_mail_now():
    """登录/取邮件路径的每日答谢结算（没到期不写盘；写盘时 mail.json 一并落）。"""
    # 登录、主页和拉邮件共用入口。补给按北京零点算，独立于答谢信的 04:00 门禁。
    from .battle_settle import _settle_seven_login_now
    _settle_seven_login_now()
    if _daily_mail_boundary_ok(l1(), state.now()):
        return 0
    if not os.path.exists(MAIL_FILE):
        return 0          # 邮件文件缺失时不推进 send_mail_time（否则白丢一天）
    n = state.mutate(settle_daily_mail, "settleDailyMail: 格琳娜每日答谢邮件")
    if n:
        _save_mails()
    return n


def settle_kalina_day(d):
    """按天复位卡琳娜点击次数（click_time 不在当前游戏日 → click_num=0）。
    这就是「点不动卡琳娜」的根因：客户端闸门是 maxClickNum−click_num≥1
    （KalinaFavorInfo::get_currentFavorRestClickNum），click_num 满 5 且永不复位
    时客户端连 Dorm/kalinaFavor 都不发。返回本轮复位了几项。"""
    now = state.now()
    k = _kalina(d)
    boundary = _day_boundary(now)
    if int(k.get("click_time") or 0) >= boundary:
        return 0
    k["click_num"] = "0"
    k["click_time"] = str(boundary)
    return 1


def settle_kalina_now():
    k = l1().get("kalina_with_user_info") or {}
    if int(k.get("click_time") or 0) >= _day_boundary(state.now()):
        return 0
    return state.mutate(settle_kalina_day, "settleKalina: 卡琳娜每日次数复位")


def _pkg_with_flat(pkg, extra="prize"):
    """package 键**平铺到响应根**，并保留 extra 指向同一份包。

    2026-10-14 实机崩溃定案：客户端 `Package::GetPackage`（VA 0x2793904）会在
    **它拿到的那个 JsonData 上**按 package 键逐个 get_Item ——
      0x2794334 `str x0,[this+0x140]`（存传入对象）→ 0x2794344 `get_Item(0)`
      （空对象直接 ArgumentOutOfRangeException）→ 0x2794370 `Contains(<键>)`
      → 命中/未命中两条路都会继续按键取值；**缺失键返回 JsonData(None)，
      再对它取子键就抛 InvalidOperationException "Instance of JsonData is not
      a dictionary"**（crashlog 20:33:40 Dorm/coffeeshop_unlock 就是这条）。
    不同端点传进来的层级不一样（咖啡厅传根、兵棋兑换传 'prize' 的值），
    所以平铺 + 同份对象两边都覆盖。
    """
    out = dict(pkg)
    out[extra] = pkg
    return out


@handler("Dorm/coffeeshop_unlock_list")
def coffeeshop_unlock_list(uid, req):
    """咖啡厅已解锁清单 → {"comic":[int],"pv":[int]}（两个键都给；客户端两个
    type 的请求读的是同一对键。**绝不回非数组**）。"""
    ex = _coffee_unlocked(l1())
    return {"comic": ex["comic"], "pv": ex["pv"]}


@handler("Dorm/coffeeshop_unlock")
def coffeeshop_unlock(uid, req):
    """解锁漫画/PV：{user_id,id,type}（type 1=comic / 2=pv，实证见本节注释）。

    扣 catchdata 行的 cost（"道具id-数量"，与客户端本地同口径），解锁态落 L1
    自定键 coffeyshop_unlocked，响应 {"prize": <package>}
    （Package::GetPackage(name='ComicPV')）。已解锁/付不起 → 空包且不动账。
    """
    kind = COFFEE_TYPES.get(str(req.get("type") or ""))
    cid = str(req.get("id") or "")
    if kind is None or not cid.isdigit():
        return {"prize": _package()}
    rows = {str(r.get("id")): r for r in _stc_list(COFFEE_TABLES[kind])}
    row = rows.get(cid)
    if row is None:
        return {"prize": _package()}
    iid, need = _coffee_cost(row)

    def apply(d):
        all_ids = _coffee_unlocked(d)
        if int(cid) in all_ids[kind]:
            return None                       # 已解锁：不重复扣
        if iid and need:
            if _item_num(d, iid) < need:
                return None
            state.add_item(d, iid, -need)
        all_ids[kind] = sorted(all_ids[kind] + [int(cid)])
        d["coffeeshop_unlocked"] = all_ids
        pkg = _prize_full_package(_prize_full_row(row.get("prize_id")))
        _grant_package(d, pkg)
        return pkg

    pkg = state.mutate(apply, "Dorm/coffeeshop_unlock %s id=%s cost=%s-%s"
                       % (kind, cid, iid, need))
    if pkg is None:
        return {"prize": _package()}
    state.log_note("Dorm/coffeeshop_unlock %s id=%s 扣 %s×%d prize=%s"
                   % (kind, cid, iid, need, row.get("prize_id")))
    return _pkg_with_flat(pkg)


def _stc_list(name):
    try:
        rows = stc(name)
    except OSError:
        return []
    return rows if isinstance(rows, list) else []


def _coffee_cost(row):
    """"道具id-数量" → (id, num)；识别不了回 (0, 0)（不扣）。"""
    c = str(row.get("cost") or "")
    if "-" in c:
        iid, _, num = c.partition("-")
        if iid.strip().isdigit() and num.strip().isdigit():
            return int(iid), int(num)
    return 0, 0


def _coffee_unlocked(d):
    """L1 coffeyshop_unlocked（自定键；口径同客户端 unlock_list 响应）
    → {"comic": [int...], "pv": [int...]}。"""
    raw = d.get("coffeeshop_unlocked")
    out = {"comic": [], "pv": []}
    if isinstance(raw, dict):
        for k in ("comic", "pv"):
            v = raw.get(k) or []
            if isinstance(v, list):
                ids = [int(x) for x in v if str(x).lstrip("-").isdigit()]
                out[k] = sorted(set(ids))
    return out


@handler("Gun/onSpecialEffect")
def gun_on_special_effect(uid, req):
    """给人形上特效 {gun_with_user_id, special_effect_id}（请求键由
    RequestOnSpecialEffect::Request 的 JsonWriter 实证）。**明文 ack []**。"""
    gid = str(req.get("gun_with_user_id") or "")
    eff = str(req.get("special_effect_id") or "0")

    def apply(d):
        for g in d.get("gun_with_user_info") or []:
            if str(g.get("id")) == gid:
                g["special_effect"] = eff
                return 1
        return 0

    n = state.mutate(apply, "Gun/onSpecialEffect gun=%s eff=%s" % (gid, eff))
    if not n:
        state.log_note("Gun/onSpecialEffect 未找到枪实例 %s（不回错，客户端只看 ack）"
                       % gid)
    return []


@handler("Gun/offSpecialEffect")
def gun_off_special_effect(uid, req):
    """卸下人形特效 {gun_with_user_id}（实测 logs/mission_bodies.log:9694）。
    **明文 ack []**（SuccessHandleData 走 WWW::get_text → CheckONE）。"""
    gid = str(req.get("gun_with_user_id") or "")

    def apply(d):
        for g in d.get("gun_with_user_info") or []:
            if str(g.get("id")) == gid:
                g["special_effect"] = "0"
                return 1
        return 0

    n = state.mutate(apply, "Gun/offSpecialEffect gun=%s" % gid)
    if not n:
        state.log_note("Gun/offSpecialEffect 未找到枪实例 %s" % gid)
    return []


@handler("Sangvis/setSpecialEffect")
def sangvis_set_special_effect(uid, req):
    """重装部队特效 {sangvis_with_user_id, special_effect}（RequestSangvisOnSpecialEffect::
    Request 实证，注意键名与 Gun 族不同）。**明文 ack []**。"""
    sid = str(req.get("sangvis_with_user_id") or "")
    eff = str(req.get("special_effect") or "0")

    def apply(d):
        for s in d.get("sangvis_with_user_info") or []:
            if str(s.get("id")) == sid:
                s["special_effect"] = eff
                return 1
        return 0

    n = state.mutate(apply, "Sangvis/setSpecialEffect id=%s eff=%s" % (sid, eff))
    if not n:
        state.log_note("Sangvis/setSpecialEffect 未找到重装实例 %s" % sid)
    return []


@handler("Dorm/kalinaFavor")
def dorm_kalina_favor(uid, req):
    """点卡琳娜（无参）。客户端 RequestClickKalina.SuccessHandleData 不读响应键，
    只本地 favor/click_num 自增 → 服务端必须自己记账（见本节注释）：
    每日 ≤ kalina_favor_n(5) 次、每次 + kalina_favor_click(5)，
    并按 kalina_favor_info 阈值升级（含 lv6/20/30 的 skin 切换）。
    """
    now = state.now()
    cfg_max = _game_config_int("kalina_favor_n", 5)
    cfg_click = _game_config_int("kalina_favor_click", 5)

    def apply(d):
        k = _kalina(d)
        settle_kalina_day(d)                  # 先按天复位
        used = int(k.get("click_num") or 0)
        if used >= cfg_max:
            return None
        k["click_num"] = str(used + 1)
        k["click_time"] = str(now)
        k["favor"] = str(int(k.get("favor") or 0) + cfg_click)
        lv, up = _kalina_apply_level(k)
        return {"favor": k["favor"], "click_num": k["click_num"],
                "level": lv, "skin": k.get("skin"), "up": up}

    res = state.mutate(apply, "Dorm/kalinaFavor")
    if res is None:
        state.log_note("Dorm/kalinaFavor 今日次数已满（上限 %d）" % cfg_max)
        return {}
    if res["up"]:
        state.log_note("Dorm/kalinaFavor 升级 -> lv%s skin=%s"
                       % (res["level"], res["skin"]))
    return {}


@handler("Dorm/kalinaFavorUpLevel")
def dorm_kalina_favor_up_level(uid, req):
    """升级卡琳娜好感等级（无参）→ 只认 {"level": int}
    （RequestKalinaUpLevel::SuccessJsonHandleData VA 0x2e9e7a4）。这里按
    kalina_favor_info 重算一次档位，幂等。"""
    def apply(d):
        k = _kalina(d)
        lv, up = _kalina_apply_level(k)
        return lv, k.get("skin"), up

    lv, skin, up = state.mutate(apply, "Dorm/kalinaFavorUpLevel")
    if up:
        state.log_note("Dorm/kalinaFavorUpLevel 升级 -> lv%s skin=%s" % (lv, skin))
    return {"level": int(lv)}


def _settle_mail_path():
    """取邮件/进主界面前的结算：卡琳娜每日复位 + 格琳娜每日答谢邮件
    + 探索归来奖励邮件 + 探索中途奖励邮件 + 特效道具补齐。四处入口都调，
    保证任一入口口径一致。"""
    settle_kalina_now()
    settle_explore_return_now()
    settle_explore_midway_now()
    settle_simulation_daily_now()   # 模拟作战票每日补到 12（北京 00:00 界）
    settle_effects_now()
    return settle_daily_mail_now()


# ---------------------------------------------------------------- 验收修复（2026-10-14）
#
# 【特效道具】客户端「人形详情 → 特效」页列的是玩家背包里的**特效类道具**
#   （item 表 5000 里 type==7 的 57 件：7001..7201，code 形如 se_part/qjyd_*）。
#   本档只有 7009/7036 且 number=0 → 列表整片空白、装不上（实机验收
#   item7_effect1_s.png）。L1 里 4 把枪的 special_effect = 7003/7002/7009/7036
#   正是 type7 道具 id，而 Gun/onSpecialEffect 只把该 id 写进枪行 —— 没有道具
#   来源就永远列不出来。这里在登录路径把缺的（或数量<=0 的）特效道具补成 1 件。
EFFECT_GRANT_NUM = 1


def _effect_item_ids():
    """data/stc/effect_item.json（客户端 5000 表 type==7 投影：id/code）。"""
    try:
        rows = stc("effect_item")
    except OSError:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        try:
            iid = int(r.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if iid > 0:
            out.append(iid)
    return out


def settle_effects(d):
    """把缺失/数量<=0 的特效道具补成 EFFECT_GRANT_NUM 件（幂等）。返回补了几件。"""
    ids = _effect_item_ids()
    if not ids:
        return 0
    items = d.setdefault("item_with_user_info", [])
    by_id = {str(i.get("item_id")): i for i in items}
    n = 0
    for iid in ids:
        row = by_id.get(str(iid))
        if row is None:
            row = {"item_id": str(iid), "number": str(EFFECT_GRANT_NUM),
                   "last_recover_time": "0"}
            items.append(row)
            by_id[str(iid)] = row
            n += 1
            continue
        try:
            cur = int(row.get("number") or 0)
        except (TypeError, ValueError):
            cur = 0
        if cur <= 0:
            row["number"] = str(EFFECT_GRANT_NUM)
            n += 1
    return n


def settle_effects_now():
    """登录路径：特效道具补齐（没缺就不写盘）。"""
    have = {str(i.get("item_id")): i.get("number")
            for i in (l1().get("item_with_user_info") or [])}
    for iid in _effect_item_ids():
        v = have.get(str(iid))
        if v is None:
            return state.mutate(settle_effects, "settleEffects: 补特效道具")
        try:
            if int(v) <= 0:
                return state.mutate(settle_effects, "settleEffects: 补特效道具")
        except (TypeError, ValueError):
            return state.mutate(settle_effects, "settleEffects: 补特效道具")
    return 0


# 【探索归来奖励】客户端**从不请求** Index/getExploreMail（实机验收：requests.log
#   里 4 处 getExploreMail 全是 127.0.0.1 直连测试），领取入口是
#   DormExploreRoomController::OpenRewardCabinet（VA 0x2fa7698，find_callers 唯一
#   命中），且发请求前被 `GameData.statics+0x998`（ExploreRewardStorage）+0x1c == 0
#   挡住（0x2fa789c/0x2fa78a0 cbz）—— 客户端没拿到「有奖励」的信号就不开柜子。
#   服务端侧改为**发一封可领取的邮件**（邮箱是验收员验证过的入口）：
#     type=1（MailType.other：列表可见集合 {1,3,4,6,9,12,13,23} 含 1，且 1 永不
#     自动删除 —— Mail::predicateCommonMail 位掩码 0x03DFF369 实证；
#     官方语义上的 MailType.exploreReturn=24 **不在**可见集合里，故不用 24），
#     标题/正文 = 探索区域的名字语言键（explore_area-1000000X，tables2/5052.json 实证）。
#   幂等：结算过的行 start_time 记进 explore_info.claimed（与 Index/getExploreMail 共用
#   同一份 claimed，两条路不会重复发奖）。
def _explore_area_key(area_id):
    """区域名字语言键（客户端 5052 StcExplore_area 的 name 列）。"""
    aid = str(area_id or "1")
    return "explore_area-1000000" + (aid if aid.isdigit() else "1")


def _pkg_flat(value):
    """package 值 → 邮件行口径的扁平字符串（list 拼逗号，dict 取 id）。"""
    if isinstance(value, (list, tuple)):
        out = []
        for x in value:
            if isinstance(x, dict):
                x = x.get("furniture_id") or x.get("id") or 0
            out.append(str(x))
        return ",".join(out)
    return str(value or "")


def _explore_mail_row(pkg, run, uid, mails, title_key, mail_type=24,
                      send_time=None):
    """探索奖励邮件行（34 字段，键集同 samples.json 的 index_getmaillist 行）。

    mail_type：24 = 探索归来奖励、25 = 探索中途奖励。客户端
    ExploreRewardStorage::RefreshRewardMail（meta 64339）**只按 type 24/25
    计数**；以前这里发 type=1，储物柜永远显示 0 奖励、点柜子只弹设施详情
    （2026-10-17 实机定位）。
    """
    nid = 1
    for m in mails:
        try:
            nid = max(nid, int(m.get("id") or 0) + 1)
        except (TypeError, ValueError):
            pass
    sent = int(send_time if send_time is not None else
               (run.get("start_time") or 0))
    return {
        "id": str(nid), "user_id": str(uid), "type": str(mail_type),
        "sub_id": "0",
        "user_exp": str(pkg.get("user_exp") or 0),
        "mp": str(pkg.get("mp") or 0), "ammo": str(pkg.get("ammo") or 0),
        "mre": str(pkg.get("mre") or 0), "part": str(pkg.get("part") or 0),
        "core": str(pkg.get("core") or 0), "gem": str(pkg.get("gem") or 0),
        "gem_pay": str(pkg.get("gem_pay") or 0),
        "gun_id": ",".join(str(g) for g in (pkg.get("gun_id") or [])),
        "sangvis": str(pkg.get("sangvis") or ""),
        "fairy_ids": _pkg_flat(pkg.get("fairy_ids")),
        "item_ids": _pkg_flat(pkg.get("item_ids")),
        "equip_ids": _pkg_flat(pkg.get("equip_ids")),
        "furniture": ",".join(str(f) for f in _furniture_ids_of(
            pkg.get("furniture"))),
        "gift": str(pkg.get("gift") or ""), "coins": str(pkg.get("coins") or ""),
        "skin": str(pkg.get("skin") or 0),
        "commander_uniform": _pkg_flat(pkg.get("commander_uniform")),
        "vehicle_component": "", "bp_pay": str(pkg.get("bp_pay") or 0),
        "chip": str(pkg.get("chip") or ""),
        "title": title_key, "content": title_key, "code": "",
        "start_time": str(sent),
        "end_time": DAILY_MAIL_END_TIME,
        "if_read": "0", "if_received": "0", "remark": "", "if_locked": 0,
    }


_MAIL_PKG_LIST_KEYS = ("gun_id", "furniture", "equip_ids", "fairy_ids",
                       "chip", "commander_uniform")
_MAIL_PKG_INT_KEYS = ("user_exp", "mp", "ammo", "mre", "part", "core",
                      "gem", "gem_pay", "bp_pay")


def _mail_row_package(row):
    """邮件行 → Package（_merge_package 可直接累加的口径）。

    邮件行把列表压成逗号串（equip_ids="150"），直接喂 _merge_package 会被
    list("150") 拆成 ['1','5','0']。这里按逗号还原 id 列表、数值键转 int，
    item_ids/gift/coins/skin/sangvis 保持字符串（官方邮件行口径）。
    """
    if not isinstance(row, dict):
        return _package()
    pkg = _package()
    for k in _MAIL_PKG_LIST_KEYS:
        v = row.get(k)
        raw = list(v) if isinstance(v, (list, tuple)) else str(v or "").split(",")
        out = []
        for x in raw:
            s = str(x).strip()
            if not s:
                continue
            out.append(int(s) if s.lstrip("-").isdigit() else s)
        pkg[k] = out
    for k in _MAIL_PKG_INT_KEYS:
        try:
            pkg[k] = int(row.get(k) or 0)
        except (TypeError, ValueError):
            pkg[k] = 0
    for k in ("item_ids", "gift", "coins", "skin", "sangvis"):
        pkg[k] = str(row.get(k) or "")
    return pkg


def settle_explore_return(d):
    """把已结束且未结算的探索行折成一封可领邮件（幂等）。返回发了几封。
    撤回的行（cancel_time != 0）不发奖。"""
    now = state.now()
    ex = _explore_info(d)
    claimed = {str(x) for x in (ex.get("claimed") or [])}
    pend = [r for r in (ex.get("list") or [])
            if 0 < int(r.get("end_time") or 0) <= now
            and not _explore_row_canceled(r)
            and str(r.get("start_time")) not in claimed]
    if not pend:
        return 0
    mails = mails_content()
    max_ret = _establish_param(d, 803, 1, 0)   # parameter_1 第一段 = 归来上限
    cur_ret = sum(1 for m in mails if isinstance(m, dict)
                  and str(m.get("type")) == "24"
                  and str(m.get("if_received")) != "1")
    n = 0
    ex_prize = ex.get("ex_prize") if isinstance(ex.get("ex_prize"), dict) else None
    for r in pend:
        if max_ret is not None and cur_ret >= max_ret:
            break                      # 柜满：不标记，腾空后下次再补
        pkg = _package()
        try:
            reward_factor = float(r.get("reward_factor") or 1.0)
        except (TypeError, ValueError):
            reward_factor = 1.0
        # 行内 time_type（不再用全局 ex['explore_time_type']）；缺键回默认档。
        tt = str(r.get("time_type") or EXPLORE_DEFAULT_TIME_TYPE)
        gift_base = EXPLORE_GIFT_BASE.get(tt, EXPLORE_GIFT_BASE["3"])
        total = reward_factor * _explore_team_bonus_mult(r)
        num = max(1, int(gift_base * total))
        # 四项馈赠只写 item_ids（4001 城市 / 4002 雪原 / 4003 森林 / 4004 荒野）
        pkg["item_ids"] = ",".join("%d-%d" % (iid, num)
                                   for iid in EXPLORE_GIFT_IDS)
        if ex_prize:
            _merge_package(pkg, ex_prize)   # 一次性额外奖励只并入第一封
            ex_prize = None
        mails.append(_explore_mail_row(pkg, r, state.ui(d).get("id"), mails,
                                       _explore_area_key(r.get("area_id")),
                                       mail_type=24, send_time=now))
        claimed.add(str(r.get("start_time")))
        cur_ret += 1
        n += 1
    ex["claimed"] = sorted(claimed)
    if n:
        ex["ex_prize"] = _package()
    return n


# 中途奖励奖池（客户端 5079）：14101-14114 装备蓝 / 14115-14129 装备绿 /
# 14130-14144 装备金；名字键 prize-100xxxxx / prize-200xxxxx 已实测存在。
EXPLORE_MIDWAY_PRIZE_POOLS = (
    (tuple(range(14101, 14115)), 60),
    (tuple(range(14115, 14130)), 30),
    (tuple(range(14130, 14145)), 10),
)


def _explore_midway_prize(rnd):
    """滚一件中途奖励 → (5079 奖品 id, Package)。"""
    total = sum(w for _p, w in EXPLORE_MIDWAY_PRIZE_POOLS)
    roll = rnd.randint(1, total)
    for pool, w in EXPLORE_MIDWAY_PRIZE_POOLS:
        roll -= w
        if roll <= 0:
            pid = rnd.choice(pool)
            return pid, _prize_package(pid)
    pid = EXPLORE_MIDWAY_PRIZE_POOLS[0][0][0]
    return pid, _prize_package(pid)


def _explore_item_pool(area_id):
    """区域 → 中途奖励道具池（game_config_info explore_items，形如
    "1:4001,...|3:6001,..."）。缺表/缺区域回四项基础馈赠。"""
    raw = _game_config_str("explore_items")
    for chunk in raw.replace("|", ";").split(";"):
        aid, _, ids = chunk.partition(":")
        if aid.strip() != str(area_id):
            continue
        out = [int(x) for x in ids.replace("|", ",").split(",")
               if x.strip().isdigit()]
        if out:
            return out
    return list(EXPLORE_GIFT_IDS)


def _item_ids_append(text, pairs):
    """'id-num,...' + [(id, num)] → 合并串（同 id 累加）。"""
    out = {}
    for iid, num in _item_chunks(text):
        out[iid] = out.get(iid, 0) + int(num)
    for iid, num in pairs:
        out[int(iid)] = out.get(int(iid), 0) + int(num)
    return ",".join("%d-%d" % (k, v) for k, v in out.items())


def _explore_reward_times(run):
    """探索行的中途奖励时间点（int 列表）。

    新行用 reward_affair_times（explore_start 写入，每轮均匀 3 个）；
    旧行没有该键时按 start_time/end_time 现算同一口径。注意它**不是**
    affairs 的 45s 剧情时间轴 —— 中途奖励每轮固定 3 个，剧情队列仍密集。
    """
    raw = run.get("reward_affair_times")
    if isinstance(raw, list) and raw:
        out = []
        for x in raw:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out
    try:
        start = int(run.get("start_time") or 0)
        end = int(run.get("end_time") or 0)
    except (TypeError, ValueError):
        return []
    if start <= 0 or end <= start:
        return []
    return _explore_midway_times(start, end)


def _explore_midway_due(run, sent, now):
    """是否还有未发送且已到点的中途奖励（settle 两条路径共用同一判据）。"""
    start = str(run.get("start_time"))
    for at in _explore_reward_times(run):
        if 0 < at <= now and "%s:%s" % (start, at) not in sent:
            return True
    return False


def settle_explore_midway(d):
    """把最近一轮探索里**已经到点**的中途奖励折成 type=25 邮件（幂等）。

    契约（2026-10-17 侦察）：客户端 ExploreRewardStorage 的 midwayRewardCount
    只数 type==25 的邮件（RefreshRewardMail meta 64339），储物柜上限来自设施
    803 的 parameter_1/2（L1 等级 6 → 归来 8 / 中途 12）。只结算最后一轮，
    旧历史行不补发；发过的 (start_time, reward_time) 记进 explore_info.midway_sent。

    时间点来自 run['reward_affair_times']（每轮固定 3 个，见 explore_start）；
    run['affairs'] 仍是 45s 一条的剧情事件，不能再拿它逐条发奖（否则一轮
    几十封 type=25）。旧行没有 reward_affair_times 时按始末时间现算 3 个，
    并把该行 dense affairs 的时间标掉，避免升级后补发洪水。
    """
    now = state.now()
    ex = _explore_info(d)
    rows = [r for r in (ex.get("list") or []) if r.get("start_time")]
    if not rows:
        return 0
    run = rows[-1]
    if _explore_row_canceled(run):
        return 0
    start = str(run.get("start_time"))
    sent = {str(x) for x in (ex.get("midway_sent") or [])}
    # 首次启用：把历史行（除最后一轮）的事件全部标成已处理，避免补发洪水。
    if "__legacy_marked" not in sent:
        for r in rows[:-1]:
            for a in r.get("affairs") or []:
                sent.add("%s:%s" % (r.get("start_time"), a.get("affair_time")))
            for at in _explore_reward_times(r):
                sent.add("%s:%s" % (r.get("start_time"), at))
        sent.add("__legacy_marked")
    # 旧行（没有 reward_affair_times）：dense affairs 只标时间、不发奖；
    # reward_affair_times 现算出来的 3 个点才是本次要补的中途奖励。
    if not isinstance(run.get("reward_affair_times"), list):
        reward = {str(x) for x in _explore_reward_times(run)}
        for a in run.get("affairs") or []:
            at = str(a.get("affair_time"))
            if at not in reward:
                sent.add("%s:%s" % (start, at))
    import random
    seed = int(str(start)[-8:] or 0)
    rnd = random.Random(seed * 131 + 17)
    mails = mails_content()
    max_mid = _establish_param(d, 803, 1, 1)   # parameter_1 第二段 = 中途上限
    cur_mid = sum(1 for m in mails if isinstance(m, dict)
                  and str(m.get("type")) == "25"
                  and str(m.get("if_received")) != "1")
    # 中途奖励按区域池发馈赠（game_config explore_items），装备池照旧。
    tt = str(run.get("time_type") or EXPLORE_DEFAULT_TIME_TYPE)
    gift_base = EXPLORE_GIFT_BASE.get(tt, EXPLORE_GIFT_BASE["3"])
    item_pool = _explore_item_pool(run.get("area_id"))
    try:
        mid_factor = float(run.get("mid_factor") or 1.0)
    except (TypeError, ValueError):
        mid_factor = 1.0
    n = 0
    for at in _explore_reward_times(run):
        key = "%s:%s" % (start, at)
        if at <= 0 or at > now or key in sent:
            continue
        if max_mid is not None and cur_mid >= max_mid:
            break                      # 柜满：不标记，腾空后下次再补
        pid, pkg = _explore_midway_prize(rnd)
        # 每件数量 = 基础档 // 10（至少 1），随 mid_factor 缩放；装备掉落保留。
        qty = max(1, gift_base // 10)
        pkg["item_ids"] = _item_ids_append(
            pkg.get("item_ids"), [(iid, qty) for iid in item_pool])
        pkg = _scale_package(pkg, mid_factor)
        title = "prize-1%07d" % pid
        mails.append(_explore_mail_row(pkg, {"start_time": at},
                                       state.ui(d).get("id"), mails, title,
                                       mail_type=25, send_time=at))
        sent.add(key)
        cur_mid += 1
        n += 1
    ex["midway_sent"] = sorted(sent)
    return n


def settle_explore_midway_now():
    """登录/取邮件路径的中途奖励结算（没新事件不写盘）。"""
    ex = l1().get("explore_info") or {}
    rows = [r for r in (ex.get("list") or []) if r.get("start_time")]
    if not rows:
        return 0
    run = rows[-1]
    if _explore_row_canceled(run):
        return 0
    sent = {str(x) for x in (ex.get("midway_sent") or [])}
    if "__legacy_marked" not in sent:
        # 首次启用：落历史标记（旧行的 dense affairs 只标不发），并顺手结算
        # 最后一轮已经到点的 reward_affair_times。旧实现这里只 return 1 不写盘，
        # 而调用方并不看返回值 → 标记永远落不了。
        n = state.mutate(settle_explore_midway,
                         "settleExploreMidway: 历史标记 + 首轮中途奖励")
        if n:
            _save_mails()
        return n
    if not _explore_midway_due(run, sent, state.now()):
        return 0
    n = state.mutate(settle_explore_midway, "settleExploreMidway: 探索中途奖励邮件")
    if n:
        _save_mails()
    return n


def settle_explore_return_now():
    """登录/取邮件路径的探索归来结算（没到期/已结算不写盘）。"""
    ex = l1().get("explore_info") or {}
    claimed = {str(x) for x in (ex.get("claimed") or [])}
    now = state.now()
    if not any(0 < int(r.get("end_time") or 0) <= now
               and not _explore_row_canceled(r)
               and str(r.get("start_time")) not in claimed
               for r in (ex.get("list") or [])):
        return 0
    n = state.mutate(settle_explore_return, "settleExploreReturn: 探索归来奖励邮件")
    if n:
        _save_mails()
    return n


# ---------------------------------------------------------------- 咖啡厅笔记薄

def _letter_rows(d):
    """L1 的 letter_with_user_info → 契约形状 {行键: {letter_id, is_sent, content}}。

    **只认字典形**：不是字典（缺失/被写成列表）就回空字典 —— 客户端拿到非字典
    会在 LitJson.JsonData.get_Keys() 抛 "Instance of JsonData is not a dictionary"
    （见 event_letter_index 的崩溃实证），所以这里绝不能把原值直接透出去。
    三个键按契约强转类型（letter_id=int、is_sent=bool、content=str），
    L1 里值多为字符串，is_sent 兼容 "0"/"1"/"" 与 bool。
    """
    raw = d.get("letter_with_user_info")
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        if not isinstance(v, dict):
            continue
        try:
            lid = int(v.get("letter_id") or 0)
        except (TypeError, ValueError):
            lid = 0
        sent = v.get("is_sent")
        if isinstance(sent, str):
            sent = sent.strip().lower() not in ("", "0", "false")
        out[str(k)] = {"letter_id": lid,
                       "is_sent": bool(sent),
                       "content": str(v.get("content") or "")}
    return out


@handler("Event/letterIndex")
def event_letter_index(uid, req):
    """咖啡厅笔记薄（笔记簿）的全部信件 —— 客户端 RequsetGetAllLetterData。

    实抓（logs/server_stdout.log:6014-6016）：`POST /index.php/1000Event/letterIndex`，
    body 走 signcode（= 会话 sign），解密后 payload 就是那 32 位 hex 会话 sign
    （req='a1fabea6bbb59f134392c4d3a6a0b12f'）——**不是 JSON 对象**，
    所以本 handler 不读任何请求字段（RequsetGetAllLetterData 的 Request 也不写
    业务字段）。

    崩溃实证（logs/crashlog.txt:9822-9828）：以前落到未注册兜底
    `{"gfserver_unhandled":"Event/letterIndex"}`，客户端
    RequsetGetAllLetterData.SuccessJsonHandleData 对响应取
    jsonData["letter_with_user_info"] 再 get_Keys() —— 兜底对象里没这个键，
    LitJson 给回一个非 Object 的 JsonData → `InvalidOperationException:
    Instance of JsonData is not a dictionary`，紧接着
    NotebookController.OnClickMenu（:9847）/ CloseCover（:9867）连抛
    NullReferenceException = 笔记薄卡死。

    契约（SuccessJsonHandleData 方法体磁盘上是反作弊密文，侦察员从
    /proc/<pid>/mem 按页 dump 后反汇编得到；本次复核过密文这一点：dis_tool
    在 0x2382ab8 打不出指令，原始字节是 5c2d3089 bd713089 这种重复模式）：
      顶层必须是 **JSON 字典**，且必须含键 `letter_with_user_info`；
      其值是字典 { <行键>: {letter_id:int, is_sent:bool, content:string} }。
      空字典 {} 合法（= 一封信都没有）。缺键、给标量或给数组都会崩。

    本服没有信件数据 → 回 {"letter_with_user_info": {}}（合法空态），
    有数据时由 _letter_rows 规整成同一形状。
    """
    return {"letter_with_user_info": _letter_rows(l1())}


# ---------------------------------------------------------------- 前进营地（Explore）
#
# 客户端契约（2026-10-13 侦察：磁盘明文 + 运行中内存按页 dump 后反汇编，
# pid 25831；工具 tools/_round2/，命令逐条记在下面注释里）：
#   · Explore/getMallList 响应必须是**顶层数组**（RequestExploreMallList::
#     SuccessJsonHandleData VA 0x2b182f4 → JsonData::get_IsArray → 逐项
#     get_Item('id')+get_Int → 按 id 查客户端本地黑市表 → ExploreMall::Init）。
#     元素键 id 必需，num/n_time/start_time/end_time/icon 在 ExploreMall::Init
#     （VA 0x2de7720）里都有 Contains 保护。
#   【2026-10-14 第二次侦察·订正】客户端「黑市行集合」不是 5028 表：
#     · 运行时实读 GameData.listExploreMall（klass=[[VA 0x7abc918]]、
#       static=[klass+0xb8]、该字段 +0x988 → tBaseDatas`1，内层 Dictionary 在
#       包装对象 +0x18；Dictionary 布局 +0x18 entries/+0x20 count、条目 stride
#       0x18、hashCode@0、key(i32)@8、value@0x10，用 listItemInfo=3314 行、
#       listPrize=11552 行先校准过）：338 条活行，id=1..357、type∈{1,3,4,52,53}、
#       prize_id=12xxx、cost='4001-8000' 之类，与 gfport/…/tables2/5055.json
#       逐行相等（工具 tools/_round3/r3_mall_cmp.py，338/338 行字段全等）。
#       5028 表（3840 行、id≥100506）在客户端这条列表里**一条都没有**。
#     · SuccessJsonHandleData 循环：查不到 id → 返回 null → `cbz x0` 直接
#       continue（0x2b18618）；查到 → ExploreMall::Init(json)（0x2b18624）。
#     · 循环之后 0x2b18718-0x2b187ac：GetCurrentTimeStamp 存进闭包（+0x10），
#       建 Predicate(<>c__DisplayClass1_0::<SuccessJsonHandleData>b__0，VA
#       0x2b1885c、size 0x7c)，对 listExploreMall 调 **RemoveAll**（泛型方法
#       0x5820868）。b__0 是**剔除谓词**（不是显示过滤器，上一轮读反了）：
#           type==2 → n_time(+0x5c) != -1 && n_time < now   ⇒ 剔除
#           type==0 → d_end_time(+0x64) != -1 && d_end_time < now ⇒ 剔除
#           其它 type → 恒定 false ⇒ 保留
#       实证：5055 里 18 条 type==2 行（响应从没写过它们的 n_time → 0<now 命中）
#       在本机客户端字典里已成为自由槽（356 槽 = 338 活行 + 18 个 hashCode=-1
#       的空槽），正好少的是那 18 条。
#     · 推论（本端点的硬约束）：**没被响应覆盖的行不会消失**（除 type0/2 会被
#       剔除），它会照常建卡；而 ExploreMall::Init 没跑过 ⇒ package(+0x70)/
#       coinDic(+0x78) 恒 null ⇒ ExchangeShopItemController.Init 两处判空抛 NRE。
#       所以响应必须覆盖客户端列表里**每一个** id；n_time 至少要保证不被剔除
#       （-1 或 >= now）。注意 type==2 行的 n_time 还是**点击闸门**的期限字段
#       （过期就只弹「错过兑换时限」，见 explore_mall_list 注释），所以 type==2
#       一律发未来时间戳。
#     · package = listPrize[prize_id]（Init 0x2de79cc-0x2de7a28：prize_id==0 整段
#       跳过；查表 helper 0x581ffd4 查不到也返回 null 照写）→ 卡片 NRE；listPrize
#       就是客户端 5079 奖池表（本轮实读 count=11552，含 5055 全部 356 个
#       prize_id，故本表每行都能拿到非空 package）。
#     · 卡片价格条会 listItemInfo[cost 每段的道具 id]（Init 0x369a994 同样是
#       helper 0x581ffd4，紧随其后的 0x369a9a0 `mov x0,xzr; bl 0x1d37280` 是
#       判空抛 NRE）→ cost 里的道具 id 必须都在客户端 5000 表里（5055 只有
#       4001-4004，全命中；见 _explore_mall_cost）。
#     · 已售罄闸门（Init 0x369b8fc-0x369b9b8）：((type==2||type==0) &&
#       GetBuyCountMax()==num) || (mallGoodType∈{0x33,0x34,0x35} && hasOwn(+0x68))。
#       5055 只有 type 1/3/4/52/53 → 前式恒假；52/53 看 hasOwn（默认 0）→ 不会售罄。
#     · num 的作用只在 QuickPurchaseBox（0x2ac38a8-0x2ac3934）：
#       max = GetBuyCountMax()!=0 ? min(GetBuyCountMax()-num, 默认上限) : 默认上限
#       → num 应发**已购数**（与 quota 相减才是剩余可买数）。
#   · Explore/buy 请求 {mall_id, cost(仅 type==4 的行), num}
#     （ExploreMall::RequestExchangeGoods VA 0x2de7ebc：0x2de7fd4 `cmp w8,#4`
#     才写 cost）；响应 {status:1=成功, prize:[package...]}（RequestExchangeHandle
#     VA 0x2de81c4）。成功后客户端自己把 num += 购买数（0x2de82b4），服务端
#     **不要**重复累加。
#   · Explore/setTeam {guns,pets,time_type} 与 Explore/setItem {item_list} 的
#     响应都走 UnityEngine.WWW::get_text → ConnectionController::CheckONE
#     （RequestExploreSetItem::SuccessHandleData VA 0x2b18b24 实证），即**明文
#     ack**：两条都已登记 gfserver.PLAIN_ACK_ROUTES，回 []。
#   · Explore/start 空 body（Request meta 95467 内无 WritePropertyName）；响应
#     由 ExploreAction::.ctor(json) 解析（VA 0x2dde10c，键 start_time/end_time/
#     cancel_time/affairs/item_id/area_id，rtkeys 实证）+ next_time
#     （SuccessJsonHandleData VA 0x2b1976c）。队伍只能来自服务端已存状态。
#   · Explore/getEvent 请求 {time:int}；响应 {event_list:[{affair_id,affair_time}],
#     next_time:int, is_prize:int}（VA 0x2b17604 + ExploreAffairArchive::.ctor
#     VA 0x2dde52c：键 slot 0x7b13360='affair_id'、0x7ae6330='affair_time'，
#     revlit2 实证）。
#   · 归来领奖的真实 URL 是 **Index/getExploreMail**（metadata 里没有
#     'Explore/getReward' 字面量）；响应 {get_list:[long,...], out:<package>}
#     （VA 0x2b17ab4：get_list 逐项 get_Long；out 交给
#     Package::GetPackage(name='ExploreReward')）。
#   · Explore/getAdaptiveTeam 响应 {guns:[str], pets:[int], start_time, end_time}
#     （ExplorationAdaptiveConfig::.ctor VA 0x369dcdc）：guns 走 get_String →
#     按 '-' 切成 GunSkinCombineInfo（无 '-' 时进 hashSetAdaptiveGuns）；
#     pets 走 get_Int。ContainsGun 比的是枪的 StcGun.id（VA 0x30557c8 处
#     `ldr w28,[x28,#0x14]`），ContainsPet 比的是 **Furniture.infoId = 家具
#     类型 id**（VA 0x3055ee8 处 `ldr w28,[x26,#0x18]`，Furniture 字段序
#     id(long)@0x10 / infoId@0x18）。
EXPLORE_PET_CLASS = "299"        # 家具表 classes/type==299 → 救助站宠物（48 行）
EXPLORE_DEFAULT_TIME_TYPE = "3"  # 5056 表：3 → 28800s / 900/900/900/300
EXPLORE_AUTO_GAP = 10800         # 官方样本 next_explore_time - end_time == 10800
EXPLORE_MALL_TABLE = "explore_mall"   # 服务端镜像 = 客户端 5055 表（356 行）
EXPLORE_MALL_NO_EXPIRE = "-1"         # n_time 哨兵：非 type2 行发它（永不失效/不剔除）
EXPLORE_MALL_SPAN = 30 * 86400        # end_time = now + SPAN；type2 行 n_time 也用它
EXPLORE_AFFAIR_MAX = 113         # 客户端 affair_server 表行数（5060：113 行）
# 归来四项馈赠（STC 5000 的 explore_loot_*）：只发 item_ids 4001-4004，不再写四资源。
EXPLORE_GIFT_IDS = (4001, 4002, 4003, 4004)
EXPLORE_GIFT_BASE = {"1": 300, "2": 500, "3": 1000}
# 队伍加成（计划 §1.4/§1.5）：常量集中便于调。
EXPLORE_GUN_BONUS_PER_LEVEL = 0.048   # 人形：min(level,100)/100 × 4.8%
EXPLORE_GUN_BONUS_ADVANTAGE = 0.08    # 优势人形每只 +8%
EXPLORE_PET_TERRAIN_BONUS = 0.05      # 匹配地形每只 +5%
EXPLORE_PET_TERRAIN_CAP = 0.20        # 地形加成上限
EXPLORE_PET_ADV_BONUS = 0.15          # 优势宠物每只 +15% 神秘目的地概率
EXPLORE_PET_ADV_CAP = 0.60            # 目的地概率上限
EXPLORE_PET_DEST_MULT = 1.5           # 命中神秘目的地收益 ×1.5
# 5049 explore_tag：1001 猫 / 1002 狗 / 1003 鸟 / 1004 其他
PET_TERRAIN_PREF = {
    "1001": ("city", "park", "bridge", "iron"),
    "1002": ("snowland", "snowforest", "snowvillage", "valley"),
    "1003": ("forest", "forest2", "grasslands"),
    "1004": ("pollute", "wasteland"),
}
# 5052 explore_area.background（区域 → 地形标签集）
EXPLORE_AREA_TERRAINS = {
    "1": ("bridge", "iron", "city", "park"),
    "2": ("snowland", "snowforest", "snowvillage"),
    "3": ("forest2", "forest", "grasslands"),
    "4": ("valley", "pollute", "wasteland"),
}


def _scale_package(pkg, factor):
    """按倍率缩放一个 Package（5054 reward1_up / mid_reward_up 用）。

    只缩放**可叠乘**的量：_PKG_KEYS 里的数值键 + item_ids/coins/gift 的
    'id-num' 计数（非零至少 1）。gun_id/furniture/equip_ids/fairy_ids/chip/
    skin/commander_uniform 等唯一物保持原样 —— 缩放它们只会复制唯一奖励。
    """
    out = dict(pkg)
    try:
        f = float(factor)
    except (TypeError, ValueError):
        f = 1.0
    if f == 1.0:
        return out
    for k in _PKG_KEYS:
        if k in _PKG_LIST_KEYS or k == "skin":
            continue
        v = pkg.get(k)
        if k in ("item_ids", "coins", "gift"):
            chunks = []
            for iid, num in _item_chunks(v):
                n = max(1, int(num * f)) if num else 0
                chunks.append("%d-%d" % (iid, n))
            out[k] = ",".join(chunks)
            continue
        try:
            out[k] = int(int(v or 0) * f)
        except (TypeError, ValueError):
            out[k] = 0
    return out


def _furniture_ids_of(value):
    """package 里的 furniture 值 → [家具类型id,…]（幂等入账用）。

    两种口径都吃：对象数组 [{'furniture_id': N, 'dorm_with_user_id': 实例id}]
    （客户端 Package::GetPackage 读的口径，也是本函数发出去的形状）、
    纯 int 数组（旧的 _prize_package 口径 / 邮件行口径）。"""
    out = []
    if isinstance(value, dict):
        value = [value]
    if isinstance(value, (list, tuple)):
        for e in value:
            if isinstance(e, dict):
                v = e.get("furniture_id") or e.get("id") or 0
            else:
                v = e
            s = str(v or "").strip()
            if s.isdigit() and int(s) > 0:
                out.append(int(s))
    return out


def _explore_info(d):
    """L1 explore_info（官方样本键集：list/next_time/ex_prize/is_auto/pets/
    items_taken/next_explore_time/end_time/explore_time_type/mp/ammo/mre/part）。"""
    ex = d.get("explore_info")
    if not isinstance(ex, dict):
        ex = d["explore_info"] = {}
    return ex


def _explore_week(now=None):
    """北京时间「周一 04:00」为界的一周 → (种子, 起, 止)。

    种子取该周周一的 ISO 年+周号（%G%V，如 202642）——同一周内恒定。
    """
    t = int(state.now() if now is None else now) + 4 * 3600   # 平移：周一 0 点对齐
    day = t - (t % 86400)
    wd = (day // 86400 + 3) % 7          # 1970-01-01 是周四 → 周一 = 0
    start = day - wd * 86400 - 4 * 3600  # 回到 UTC 时间戳
    return int(time.strftime("%G%V", time.gmtime(start))), start, start + 7 * 86400


def _explore_own_guns(d):
    """玩家自有枪的 gun_id（去重保序）。优势人形比的是 5005 枪 id。"""
    out = []
    for r in d.get("gun_with_user_info") or []:
        gid = str(r.get("gun_id") or "")
        if gid.isdigit() and gid not in out:
            out.append(gid)
    return out


def _explore_gun_entries(d):
    """gun_id → 探索行 `gun_ids` 的官方写法：**"gunId_skinId"**（无皮肤时裸 id）。

    官方 explore_info 样本（index_live.json）里是
    `['20005_11407','352','36','391','80']`；客户端 GetTeam() 按 '_' 拆出
    gunId/skinId 再查 Gun。只发裸 id 时 MOD/带皮肤枪的解析会丢人，
    ExploreDramaAffairManager.InitData 的队伍人数不足 → 事件池为空 →
    NextScript NRE → 实况停播（转播终端看不了）。2026-10-17 定案。
    """
    out = {}
    for r in d.get("gun_with_user_info") or []:
        gid = str(r.get("gun_id") or "")
        if not gid.isdigit():
            continue
        skin = str(r.get("skin") or "0").strip()
        out[gid] = gid if skin in ("", "0") else "%s_%s" % (gid, skin)
    return out


def _pet_furniture_ids():
    """家具表里 classes/type == 299 的 id = 救助站宠物类型 id 集合。"""
    try:
        rows = stc("furniture")
    except OSError:
        return set()
    out = set()
    for r in rows:
        if (str(r.get("classes")) == EXPLORE_PET_CLASS
                or str(r.get("type")) == EXPLORE_PET_CLASS):
            out.add(str(r.get("id")))
    return out


def _explore_pet_rows(d):
    """玩家自有的宠物家具行（furniture_with_user_info 里 furniture_id 属宠物集）。"""
    pets = _pet_furniture_ids()
    return [r for r in (d.get("furniture_with_user_info") or [])
            if str(r.get("furniture_id")) in pets]


# ---- 优势名单池（批次3-14：人形池 = 全游戏、宠物池 = 救助站四类）---------------
# 契约 rules②③④：人形 10 个 = 2×5★+3×4★+3×3★+2×2★（**全游戏池**，不是玩家自有），
# 宠物 4 个 = 救助站四类池各 1。客户端只按返回数组的 Count 建图标
# （DormExplorationFormationController::RefreshAdaptivePanel VA 0x3053098 循环
# get_listAdaptiveGuns().Count），数量与配比由服务端定。
ADAPTIVE_GUN_MIX = ((5, 2), (4, 3), (3, 3), (2, 2))    # 契约 rules③ 的星级配比
ADAPTIVE_GUN_MAX_ID = 9000        # 只从基础池滚（同 handlers.py:4555 的既有约定）
ADAPTIVE_PET_TYPES = ("1001", "1002", "1003", "1004")  # 猫/狗/鸟/其他（5049 第 5 列）


def _adaptive_gun_pool():
    """优势人形池 = stc 5005 里 id < 9000 的行，按 **col10 = rank** 分桶。

    为什么 <9000：MOD 变体（20001..）、NPC/剧情版（9001..）、换弹皮肤枪
    （30156/30164/30229）自动出局，与项目既有「基础池 id<9000」约定一致
    （handlers.py:4555）。实测 458 行 → 5★202 / 4★125 / 3★98 / 2★33
    （**无 6★、无 1★**，与 2/3/4/5★ 档位正好吻合）。
    星级取 col10 rank，**不是** col50 rank_display（两者只对 60 行 is_additional
    的联动/合作枪不同）。
    col47 = is_additional：1 = 联动/合作角色（1001..1046 诺爱尔/吉尔/亨丽埃塔等，
    外加 9056/9057/9107/9108 的 NPC 版）。联动角色不进优势人形池（用户口径，
    2026-10-17），所以这里直接剔除；基础池 458 → 412 行。
    """
    try:
        rows = stc("5005")
    except OSError:
        return {}
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    buckets = {}
    for r in rows:
        try:
            gid = int(r[0])
            rank = int(r[10])
        except (IndexError, TypeError, ValueError):
            continue
        if gid <= 0 or gid >= ADAPTIVE_GUN_MAX_ID:
            continue
        if str(r[47] if len(r) > 47 else "0") == "1":
            continue
        buckets.setdefault(rank, []).append(gid)
    return buckets


def _adaptive_pick_guns(rnd):
    """按 ADAPTIVE_GUN_MIX 抽 10 个人形（桶内 sample；桶不足则退化为该桶全部）。

    池远大于需求（5★202/4★125/3★98/2★33），退化分支只是防御。
    """
    buckets = _adaptive_gun_pool()
    out = []
    for rank, n in ADAPTIVE_GUN_MIX:
        pool = sorted(buckets.get(rank) or [])
        if pool:
            out.extend(rnd.sample(pool, min(n, len(pool))))
    return out


# 5049（extra_spine）不在盘时的**回退表**：bonus_id → 宠物类别（列 5）。
# 只收非空类别（48 项；表里另 78 项该列为空串，对唯一调用方 _adaptive_pet_pool
# 等价于“无类别”）。表一旦落盘 stc("5049") 接管。
_PET_TYPE_FALLBACK = {
    2101: '1001', 2102: '1001', 2103: '1001', 2104: '1001', 2105: '1001', 2107: '1001',
    2201: '1002', 2202: '1002', 2203: '1002', 2204: '1002', 2205: '1002', 2206: '1002',
    3022: '1001', 3024: '1002', 3027: '1001', 3031: '1001', 3033: '1003', 3034: '1003',
    3035: '1003', 3036: '1003', 3037: '1003', 3039: '1003', 3044: '1004', 3045: '1004',
    3046: '1004', 3047: '1004', 3048: '1004', 3049: '1002', 3050: '1001', 3051: '1002',
    3053: '1002', 3057: '1001', 3058: '1002', 3060: '1002', 3062: '1002', 3067: '1003',
    3071: '1002', 3075: '1002', 3085: '1003', 3086: '1004', 3087: '1004', 3088: '1004',
    3090: '1002', 3092: '1004', 3100: '1002', 3101: '1002', 3104: '1002', 3108: '1004',
}
def _pet_type_of_bonus():
    """家具 bonus_id → 宠物类别（"1001"猫 / "1002"狗 / "1003"鸟 / "1004"其他）。

    来源 = 客户端 **5049** 表（extra_spine）第 5 列，键 = 家具行 `bonus_id`
    （客户端 CommonPetListController::InitFilter VA 0x2ba3884 把四个类别字符串
    写死绑定到 1001..1004）。

    **5049.json 不在 server/data/stc**（真源 data/cdn/stc_package.zip；已解析副本
    在 gfport/port/out/stc/tables2/5049.json，126 行 6 列，48 个宠物家具的
    bonus_id 全部命中：猫11/狗19/鸟8/其他10）→ 表在盘上就用它分类；不在则用模块级
    _PET_TYPE_FALLBACK（同表那 48 个非空类别逐项拷入）——旧行为是回空表，调用方
    退化为「从 48 行池里抽 4」，四类各 1 永不成立（2026-10-16 直连复验失败项）。
    **不按家具 code 名字猜类别**（实测 code 名毫无规律：ZongziMao/CyberpunkCat 是猫、
    2022EclipseActivity_uncledog 是狗、2021Summer_SeaMew 是鸟、sppet_sp4/reindeer
    是其他 → 关键词法会猜错）。
    """
    out = {}
    try:
        rows = stc("5049")
    except OSError:
        return dict(_PET_TYPE_FALLBACK)
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    for r in rows:
        try:
            out[int(r[0])] = str(r[5] or "")
        except (IndexError, TypeError, ValueError):
            continue
    return out


def _pet_tag_by_furniture():
    """宠物家具 id（Furniture.infoId）→ 5049 类别（1001 猫/1002 狗/1003 鸟/1004 其他）。

    类别取自家具行 bonus_id 经 _pet_type_of_bonus() 查 5049；未分类的宠物回空。
    """
    types = _pet_type_of_bonus()
    out = {}
    for r in _stc_objs("furniture"):
        if not isinstance(r, dict):
            continue
        if not (str(r.get("classes")) == EXPLORE_PET_CLASS
                or str(r.get("type")) == EXPLORE_PET_CLASS):
            continue
        try:
            fid = int(r.get("id") or 0)
            bid = int(r.get("bonus_id") or 0)
        except (TypeError, ValueError):
            continue
        tag = types.get(bid)
        if fid > 0 and tag:
            out[str(fid)] = tag
    return out


def _adaptive_pet_pool():
    """救助站宠物池 → (按类别的池, 全池)。

    池 = furniture 表里 classes/type == 299 的行（48 行）；类别取自 5049
    （见 _pet_type_of_bonus）。5049 缺表时只有全池可用。
    元素 = **家具表 id**（= 客户端 `Furniture.infoId`，也是 L1
    furniture_with_user_info 的 furniture_id），不是 5049 的类别号。
    """
    try:
        rows = stc("furniture")
    except OSError:
        return {}, []
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    types = _pet_type_of_bonus()
    by_type = {}
    all_ids = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if not (str(r.get("classes")) == EXPLORE_PET_CLASS
                or str(r.get("type")) == EXPLORE_PET_CLASS):
            continue
        try:
            fid = int(r.get("id") or 0)
            bid = int(r.get("bonus_id") or 0)
        except (TypeError, ValueError):
            continue
        if fid <= 0:
            continue
        all_ids.append(fid)
        t = types.get(bid)
        if t:
            by_type.setdefault(t, []).append(fid)
    return by_type, all_ids


def _adaptive_pick_pets(rnd):
    """抽 4 个宠物：救助站四类各 1（契约 rules④）。

    5049 缺表（当前状态）→ 分类不可用，退化为「从 48 行池里抽 4」并留痕；
    表落盘后自动切到「四类各 1」，无需改代码。
    """
    by_type, all_ids = _adaptive_pet_pool()
    out = []
    if by_type:
        for t in ADAPTIVE_PET_TYPES:
            pool = sorted(by_type.get(t) or [])
            if pool:
                out.append(rnd.choice(pool))
    if not out:
        pool = sorted(all_ids)
        if pool:
            state.log_note("Explore/getAdaptiveTeam 5049 缺表 → 宠物退化为全池抽 "
                           "（池 %d 行）" % len(pool))
            out = rnd.sample(pool, min(4, len(pool)))
    return out


def _explore_adaptive(d, now=None):
    """本周优势名单：种子 = ISO 周号（_explore_week），结果同周恒定。

    guns = **5005 全游戏池**按 rank 配比 2×5★+3×4★+3×3★+2×2★ 抽 10（契约
    rules②③；旧实现抽的是玩家自有的 3 把，且会把 MOD 变体（如 20005）当优势枪）；
    pets = 救助站四类池各 1（契约 rules④；旧实现抽的是玩家自有的 2 个）。

    guns 是**枪 id 的字符串**（客户端 ctor 走 get_String → 无 '-' 时进
    hashSetAdaptiveGuns），pets 是**家具 infoId 的整数**（Furniture.infoId）。
    """
    import random
    seed, start, end = _explore_week(now)
    rnd = random.Random(seed)
    pick_g = _adaptive_pick_guns(rnd)
    pick_p = _adaptive_pick_pets(rnd)
    return {"guns": [str(g) for g in sorted(pick_g)],
            "pets": sorted(int(p) for p in pick_p),
            "start_time": start, "end_time": end}


def _explore_mall_rows():
    """StcExplore_mall 行（data/stc/explore_mall.json，mtime 热加载）。

    列 [id, type, prize_id, cost, quota, clear_cycle] —— 内容 = 客户端 **5055**
    表 356 行逐行相等（2026-10-14 用运行中客户端的 GameData.listExploreMall
    逐行核对：338 条活行全部命中，含 id/type/prize_id/cost/quota 列），所以响应
    里的 id 必然能命中客户端本地这张表、而 5028 表的 id（10 万级）一条都不在
    客户端的黑市列表里（旧口径用的就是 5028，等于给空气发数据）。
    """
    try:
        rows = stc(EXPLORE_MALL_TABLE)
    except OSError:
        return []
    return rows if isinstance(rows, list) else []


def _explore_mall_by_id():
    out = {}
    for r in _explore_mall_rows():
        if str(r.get("id", "")).lstrip("-").isdigit():
            out[int(r["id"])] = r
    return out


def _explore_mall_cost(row):
    """该行代价 → [(道具id, 数量), ...]；识别不了回 None（**不扣**，见 remaining）。

    客户端本地 5055 的 cost 列是字符串，多段用 '|'/',' 分隔、段内 'id-数量'
    （实测：'4001-8000'、'4001-1500|4004-1500'），卡片价格条逐段查客户端 5000
    道具表（Init 0x369a994 用返回 null 的 helper 查表，随后判空抛 NRE）。所以：
      · 每段都必须是 'id-数量'（或裸 id ⇒ 该道具 ×1）；
      · 每个 id 都必须在客户端 5000 表里（data/stc/item_ids.json）——否则客户端
        画价格条就会 NRE，这种行服务端也不该扣（扣了玩家也看不到价格）。
    """
    raw = str(row.get("cost") or "")
    pairs = []
    for chunk in raw.replace("|", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        iid, sep, cnt = chunk.partition("-")
        if sep:
            if not (iid.strip().isdigit() and cnt.strip().isdigit()):
                return None
            pairs.append((int(iid), int(cnt)))
        elif chunk.isdigit():
            pairs.append((int(chunk), 1))
        else:
            return None
    if not pairs:
        return None
    known = _mall_item_ids()
    for iid, _cnt in pairs:
        if iid not in known:
            return None
    return pairs


_MALL_ITEM_IDS = None


def _mall_item_ids():
    """data/stc/item_ids.json（客户端 5000 表 id 全集，一次性缓存）。"""
    global _MALL_ITEM_IDS
    if _MALL_ITEM_IDS is None:
        try:
            rows = stc("item_ids")
        except OSError:
            rows = []
        _MALL_ITEM_IDS = {int(x) for x in rows if str(x).lstrip("-").isdigit()}
    return _MALL_ITEM_IDS


def _explore_mall_shelf():
    """本次要发行的货架行 = 表里**所有**行（客户端黑市列表里的 id 必须全覆盖）。

    2026-10-14 二次侦察后订正（见本节顶部 5 条硬约束）：
      · 客户端对「响应没覆盖到的 id」既不会隐藏也不会删（type 0/2 才会被
        RemoveAll 剔除），行还在列表里就照常建卡，而 package/coinDic 恒 null
        ⇒ 卡片 Init 必 NRE。所以不能像旧口径那样只挑 6 行 —— 少发哪一行，
        那一行就是一次崩溃；全发（356 行、id 全命中）才安全。
      · 也不按 cost/prize 过滤：本表 356 行 prize_id 全 >0 且都在客户端
        listPrize 里（package 非空），cost 只用 4001-4004（都在 5000 表里，
        价格条查得到），逐行核对过，没有需要「藏起来」的行。
      · L1 explore_info.mall_ids（id 数组）仍可显式覆盖（诊断用，只发列出的行）。
    """
    rows = _explore_mall_rows()
    want = (l1().get("explore_info") or {}).get("mall_ids")
    if isinstance(want, list) and want:
        by_id = _explore_mall_by_id()
        return [by_id[int(i)] for i in want
                if str(i).lstrip("-").isdigit() and int(i) in by_id]
    out = []
    for r in rows:
        if not str(r.get("id", "")).lstrip("-").isdigit():
            continue
        out.append(r)
    return out


def _explore_time_type_row(tt):
    """5056 StcExplore_time_type 行：客户端表列 [id,duration,reward_item_type,
    mp,ammo,mre,part,draw_event_id]（tables2/5056.json 实证）。服务端缺表回 None。"""
    try:
        rows = stc("explore_time_type")
    except OSError:
        return None
    for r in rows if isinstance(rows, list) else []:
        if str(r.get("id")) == str(tt):
            return r
    return None


def _explore_duration(tt):
    """探索时长（秒）：表里没有就按 time_type*3600*2 兜底（3 → 21600）。"""
    r = _explore_time_type_row(tt)
    if isinstance(r, dict) and str(r.get("duration", "")).isdigit():
        return max(600, int(r["duration"]))
    return max(600, int(tt) * 7200 if str(tt).isdigit() else 28800)


def _explore_midway_times(start, end):
    """一轮探索的中途奖励时间点：**固定 3 个**（硬性要求），均匀分布。

    只用于邮件奖励（type=25）；Explore/getEvent 的剧情事件仍是
    _explore_affairs 的 45s 一条 —— 客户端实况队列依赖那个密度，两者不能合并。
    """
    start, end = int(start), int(end)
    span = max(1, end - start)
    n = 3
    return [int(start + (i + 1) * span // (n + 1)) for i in range(n)]


def _explore_affairs(rnd, start, end, step=45, cap=800):
    """一轮探索的途中事件：每 step 秒一条，铺满整轮。

    2026-10-18 定案：客户端自己的回退池（5051 客户端表）滚出来的 affair_id
    会去查脚本表，查不到就 currentAffair=null → ExploreDramaController::NextScript
    空引用（实况屏黑屏、事件断流）。服务端下发的 affairs 进的是客户端的
    "服务端队列"，队列非空时它根本不会走回退池 —— 所以这里要保证整轮不断粮。
    一条 affair 的脚本约播 3 条文本 / 45 秒，step=45 正好接上。
    """
    span = max(1, end - start)
    n = min(cap, max(1, span // step))
    return [{"affair_id": str(rnd.randint(1, EXPLORE_AFFAIR_MAX)),
             "affair_time": str(start + step * (i + 1))}
            for i in range(n)]


def _explore_team(d, ex):
    """出发队伍：优先 setTeam 保存的选择（逐项校验玩家确实拥有），否则自动编队。

    **guns 里存的是人形实例 id（gun_with_user_info.id），不是 gun_id**：
    客户端编队界面把实例 id 写进 Explore/setTeam，旧实现拿它和 gun_id 比，
    永远匹配不上 → 退化成「背包前 5 把」（MOD 枪），实况队伍/事件文本全错。
    这里两种口径都吃，并同时产出官方 `gunId_skinId` 写法（带皮肤时）。
    返回 {"guns":[gun_id], "gun_entries":[官方 gun_ids 串], "pets":[...],
          "pet_ids":[...], "gun_rows":[{id,gun_id,level}],
          "pet_rows":[{id,furniture_id}]}。
    """
    guns = _explore_own_guns(d)
    inst = {str(r.get("id")): r for r in d.get("gun_with_user_info") or []}
    pet_inst = {str(r.get("id")): str(r.get("furniture_id"))
                for r in _explore_pet_rows(d)}
    t = ex.get("team") if isinstance(ex.get("team"), dict) else {}

    def entry_of(row, gid):
        skin = str((row or {}).get("skin") or "0").strip()
        return gid if skin in ("", "0") else "%s_%s" % (gid, skin)

    def detail_of(row, gid, iid):
        try:
            level = int((row or {}).get("gun_level") or 0)
        except (TypeError, ValueError):
            level = 0
        return {"id": str(iid), "gun_id": gid, "level": level}

    tg, entries, gun_rows = [], [], []
    for g in t.get("guns") or []:
        s = str(g)
        row = inst.get(s)
        gid = str(row.get("gun_id")) if row else s
        if gid not in guns or gid in tg:
            continue
        tg.append(gid)
        entries.append(entry_of(row, gid))
        gun_rows.append(detail_of(row, gid, s if row else gid))
    tp = [str(p) for p in (t.get("pets") or []) if str(p) in pet_inst]
    if not tg:
        seen = set()
        for r in d.get("gun_with_user_info") or []:
            gid = str(r.get("gun_id") or "")
            if gid in guns and gid not in seen:
                seen.add(gid)
                tg.append(gid)
                entries.append(entry_of(r, gid))
                gun_rows.append(detail_of(r, gid, r.get("id")))
            if len(tg) >= 5:
                break
    if not tp:
        tp = list(pet_inst.keys())
    return {"guns": tg, "gun_entries": entries, "pets": tp,
            "pet_ids": [pet_inst[p] for p in tp], "gun_rows": gun_rows,
            "pet_rows": [{"id": p, "furniture_id": pet_inst[p]}
                         for p in tp]}


def _explore_pet_dest_chance(pets):
    """优势宠物 → 命中神秘目的地的概率（每只 +15%，上限 60%）。"""
    n = sum(1 for p in pets
            if isinstance(p, dict) and p.get("advantage"))
    return min(EXPLORE_PET_ADV_CAP, n * EXPLORE_PET_ADV_BONUS)


def _explore_team_bonus_snapshot(team, adaptive, rnd):
    """出发时固化的队伍加成快照（归来结算只认这份快照，中途不受影响）。

    guns：[{id 实例, gun_id, level, advantage}]；pets：[{id 实例, furniture_id,
    tag 5049 类别, advantage}]；destination 按优势宠物数量在此刻抽定并固定。
    """
    adv_guns = {str(g) for g in (adaptive or {}).get("guns") or []}
    adv_pets = set()
    for p in (adaptive or {}).get("pets") or []:
        try:
            adv_pets.add(int(p))
        except (TypeError, ValueError):
            continue
    tags = _pet_tag_by_furniture()
    guns = []
    for g in team.get("gun_rows") or []:
        try:
            level = int(g.get("level") or 0)
        except (TypeError, ValueError):
            level = 0
        guns.append({"id": str(g.get("id") or ""),
                     "gun_id": str(g.get("gun_id") or ""), "level": level,
                     "advantage": str(g.get("gun_id") or "") in adv_guns})
    pets = []
    for p in team.get("pet_rows") or []:
        fid = str(p.get("furniture_id") or "")
        try:
            advantage = int(fid) in adv_pets
        except (TypeError, ValueError):
            advantage = False
        pets.append({"id": str(p.get("id") or ""), "furniture_id": fid,
                     "tag": tags.get(fid, ""), "advantage": advantage})
    chance = _explore_pet_dest_chance(pets)
    return {"guns": guns, "pets": pets,
            "destination": bool(rnd.random() < chance)}


def _explore_team_bonus_mult(run):
    """归来奖励总倍率 = 1 + 人形加成 + 宠物地形加成；destination 再 ×1.5。

    人形：每人 min(level,100)/100 × 4.8%，优势人形再 +8%。
    宠物：匹配区域地形（5052 background）每只 +5%（上限 20%）。
    旧行没有 team_bonus 快照 → 倍率 1.0（不加成，也不惩罚）。
    """
    snap = run.get("team_bonus") if isinstance(run, dict) else None
    if not isinstance(snap, dict):
        return 1.0
    gun_bonus = 0.0
    for g in snap.get("guns") or []:
        if not isinstance(g, dict):
            continue
        try:
            level = int(g.get("level") or 0)
        except (TypeError, ValueError):
            level = 0
        gun_bonus += min(max(level, 0), 100) / 100.0 * EXPLORE_GUN_BONUS_PER_LEVEL
        if g.get("advantage"):
            gun_bonus += EXPLORE_GUN_BONUS_ADVANTAGE
    terrains = set(EXPLORE_AREA_TERRAINS.get(str(run.get("area_id")), ()))
    match = 0
    for p in snap.get("pets") or []:
        if not isinstance(p, dict):
            continue
        pref = PET_TERRAIN_PREF.get(str(p.get("tag") or ""), ())
        if pref and terrains and set(pref) & terrains:
            match += 1
    terrain_bonus = min(EXPLORE_PET_TERRAIN_CAP,
                        match * EXPLORE_PET_TERRAIN_BONUS)
    mult = 1.0 + gun_bonus + terrain_bonus
    if snap.get("destination"):
        mult *= EXPLORE_PET_DEST_MULT
    return mult


def _explore_row_canceled(r):
    """行是否被提前撤回（cancel_time != 0）。

    客户端 ExploreAction::.ctor（VA 0x2dde10c）对 cancel_time != 0 且
    < end_time 的行把 end_time **钳成 cancel_time** → 该行立即算「已结束/
    非进行中」（+0x24 isActive = end_time >= now）。服务端同口径：撤回的行
    不算进行中，也不再发归来奖励（撤回 = 放弃奖励）。
    """
    return int(r.get("cancel_time") or 0) != 0


def _explore_active_row(ex, now):
    """当前未结束的探索行（没有就回 None）。撤回的行不算。"""
    for r in reversed(ex.get("list") or []):
        if _explore_row_canceled(r):
            continue
        if int(r.get("end_time") or 0) > now:
            return r
    return None


@handler("Explore/getAdaptiveTeam")
def explore_get_adaptive_team(uid, req):
    """优势人形/宠物（本周）。请求空 body（Request meta 95461 内无 WritePropertyName）。

    响应四个键在 ExplorationAdaptiveConfig::.ctor（VA 0x369dcdc）里都是直取
    （无 Contains 保护）→ 必须全部给：guns（字符串数组，枪类型 id）、
    pets（整数数组，家具类型 id）、start_time / end_time（时间串）。
    同一周内结果稳定；同时把结果写进 L1 explore_info.adaptive 便于对账。
    """
    def apply(d):
        ad = _explore_adaptive(d)
        _explore_info(d)["adaptive"] = ad
        return ad

    ad = state.mutate(apply, "Explore/getAdaptiveTeam")
    return {"guns": list(ad["guns"]), "pets": list(ad["pets"]),
            "start_time": str(ad["start_time"]), "end_time": str(ad["end_time"])}


@handler("Explore/setTeam")
def explore_set_team(uid, req):
    """保存编队 {guns,pets,time_type}。**明文 ack**（CheckONE）：见本节顶部注释，
    已登记 gfserver.PLAIN_ACK_ROUTES，回 []。"""
    guns = [str(g) for g in (req.get("guns") or []) if str(g).isdigit()]
    pets = [str(p) for p in (req.get("pets") or []) if str(p).isdigit()]
    tt = str(req.get("time_type") or "")

    def apply(d):
        ex = _explore_info(d)
        ex["team"] = {"guns": guns, "pets": pets,
                      "time_type": int(tt) if tt.isdigit() else 0}
        if tt.isdigit():
            ex["explore_time_type"] = tt
        if pets:
            ex["pets"] = pets
        return True

    state.mutate(apply, "Explore/setTeam guns=%d pets=%d tt=%s"
                 % (len(guns), len(pets), tt))
    return []


# 5054 StcExplore_item：id / explore_time_down / mid_reward_up / reward1_up /
# area_id_up。6001-6003 时长 ×0.9/0.8/0.7，6004-6006 中途 ×1.1/1.2/1.3，
# 6007-6009 归来 ×1.1/1.2/1.3，6010-6013 area_id_up='1:7'..'4:7'。
_EXPLORE_ITEM_COLUMNS = ("id", "explore_time_down", "mid_reward_up",
                         "reward1_up", "area_id_up")


def _explore_item_row(item_id):
    """5054 行（列名见上）；不是 5054 里的 id 回 None。"""
    try:
        rows = _stc_objs("explore_item")
    except Exception:  # noqa: BLE001 —— 缺表时不带任何加成
        return None
    for r in rows:
        if isinstance(r, dict):
            if str(r.get("id")) == str(item_id):
                return r
            continue
        try:
            if str(r[0]) == str(item_id):
                return dict(zip(_EXPLORE_ITEM_COLUMNS, r))
        except (IndexError, TypeError):
            continue
    return None


def _explore_item_effects(items_taken):
    """5054 携带道具的乘区 → (time_factor, mid_factor, reward_factor, area_up)。

    只认 5054 里存在的 id：实抓 Explore/setItem 是 {"item_list":[41,42]}
    （采购币/兑换券），它们不是探索道具，绝不能因为“携带”被扣或产生乘区。
    time_factor 下限 0.5；mid/reward 上限 2.0（防止叠乘失控）。
    area_id_up 解析成 {base_area: target_area}，目标区域是否存在由调用方校验。
    """
    time_factor = mid_factor = reward_factor = 1.0
    area_up = {}
    for iid in items_taken:
        row = _explore_item_row(iid)
        if not row:
            continue
        try:
            time_factor *= float(row.get("explore_time_down") or 1.0)
        except (TypeError, ValueError):
            pass
        try:
            mid_factor *= float(row.get("mid_reward_up") or 1.0)
        except (TypeError, ValueError):
            pass
        try:
            reward_factor *= float(row.get("reward1_up") or 1.0)
        except (TypeError, ValueError):
            pass
        up = str(row.get("area_id_up") or "").strip()
        if ":" in up:
            base, _, target = up.partition(":")
            if base.strip().isdigit() and target.strip().isdigit():
                area_up[int(base)] = int(target)
    return (max(0.5, time_factor), min(2.0, mid_factor),
            min(2.0, reward_factor), area_up)


def _explore_area_ids():
    """5052 explore_area 的合法区域 id 集合（本档 1..4）。"""
    out = set()
    for r in _stc_objs("explore_area"):
        if isinstance(r, dict):
            v = r.get("id")
        else:
            v = r[0] if r else None
        if str(v).isdigit():
            out.add(int(v))
    return out


@handler("Explore/setItem")
def explore_set_item(uid, req):
    """保存探索携带道具 {item_list:[...]}（键名由 RequestExploreSetItem::Request
    的 JsonWriter 实证：0x2b18990 WritePropertyName 'item_list'）。**明文 ack**。

    这里只存 items_taken，不在 setItem 时校验/扣道具：客户端可能先选后得，
    真正的「是否持有」检查放在 Explore/start 出发时做（5054 之外的 id 一律忽略）。
    """
    items = req.get("item_list") or []
    if not isinstance(items, list):
        items = [items]
    ids = [int(i) for i in items if str(i).strip().lstrip("-").isdigit()]

    def apply(d):
        _explore_info(d)["items_taken"] = ids
        return True

    state.mutate(apply, "Explore/setItem n=%d" % len(ids))
    return []


@handler("Explore/start")
def explore_start(uid, req):
    """出发探索（空 body）。队伍来自服务端已保存的编队（Explore/setTeam），
    没有就用自有枪/宠物自动编队 —— 客户端 start 请求里不带队伍。

    响应 = 新行动行本身（ExploreAction::.ctor 解析 start_time/end_time/
    cancel_time/affairs/item_id/area_id）+ next_time。已在进行中的行动幂等返回。
    """
    now = state.now()

    def apply(d):
        ex = _explore_info(d)
        cur = _explore_active_row(ex, now)
        if cur is not None:
            return cur
        import random
        tt = str(ex.get("explore_time_type") or EXPLORE_DEFAULT_TIME_TYPE)
        # 5054 携带道具：只认表内 id、且当前持有数量 > 0 的才生效/扣 1；
        # 41/42 等非 5054 id 原样保留在 items_taken 里但不参与任何结算。
        used_items, seen = [], set()
        for iid in ex.get("items_taken") or []:
            s = str(iid).strip()
            if not s.isdigit():
                continue
            iid = int(s)
            if iid in seen or not _explore_item_row(iid):
                continue
            if _item_num(d, iid) <= 0:
                continue
            seen.add(iid)
            used_items.append(iid)
        time_factor, mid_factor, reward_factor, area_up = \
            _explore_item_effects(used_items)
        # round：5054 表里的 0.8999999… 直接 int() 会得到 25919（少 1 秒）。
        dur = max(600, int(round(_explore_duration(tt) * time_factor)))
        team = _explore_team(d, ex)
        seed, _, _ = _explore_week(now)
        rnd = random.Random(seed * 31 + now // 3600)
        # 区域：客户端 5052 StcExplore_area 只有 id 1..4（tables2/5052.json 实证）
        area = rnd.randint(1, 4)
        up = area_up.get(area)
        if up is not None:
            if up in _explore_area_ids():
                area = up
            else:
                state.log_note("Explore/start area_id_up 目标区域 %s 不在 5052 表"
                               "（基础区域 %s 保留）" % (up, area))
        target = rnd.randint(1, 100)     # target_id 语义未确认（客户端不解析它）
        # 本周优势名单（同周恒定）：出发时固化队伍加成快照，归来只认这份快照。
        adaptive = _explore_adaptive(d, now)
        ex["adaptive"] = adaptive
        team_bonus = _explore_team_bonus_snapshot(team, adaptive, rnd)
        entries = _explore_gun_entries(d)
        row = {
            "user_id": str(state.ui(d).get("id") or ""),
            "start_time": str(now), "end_time": str(now + dur),
            "cancel_time": "0",
            "affairs": _explore_affairs(rnd, now, now + dur),
            # 中途奖励时间点（每轮固定 3 个，与 affairs 的 45s 密度解耦）
            "reward_affair_times": [str(t) for t in
                                    _explore_midway_times(now, now + dur)],
            # 官方口径 "gunId_skinId"：优先用 setTeam 选中的**实例**皮肤
            "gun_ids": list(team.get("gun_entries") or
                            [entries.get(str(g), str(g)) for g in team["guns"]]),
            "pet_ids": [str(p) for p in team["pet_ids"]],
            "area_id": str(area), "target_id": str(target),
            "item_id": str((ex.get("items_taken") or [0])[0] or 0),
            "draw_event_prize": "1",
            # 本轮结算参数：不再依赖会被下一次 setItem 覆盖的 ex['items_taken']
            "time_type": tt,
            "items_taken": [str(i) for i in used_items],
            "time_factor": time_factor,
            "mid_factor": mid_factor,
            "reward_factor": reward_factor,
            "area_id_up": area_up,
            # 归来倍率快照（人形等级/优势、宠物类别/优势、目的地已抽定）
            "team_bonus": team_bonus,
        }
        for iid in used_items:           # 出发扣道具（每个 5054 id 1 件）
            state.add_item(d, iid, -1)
        rows = list(ex.get("list") or [])
        rows.append(row)
        ex["list"] = rows[-20:]          # 只留最近 20 条历史（客户端只读最近一条）
        ex["pets"] = [str(p) for p in team["pets"]]
        ex["explore_time_type"] = tt
        ex["end_time"] = now + dur
        ex["next_time"] = now + dur
        ex["next_explore_time"] = now + dur + EXPLORE_AUTO_GAP
        if ex.get("is_auto") in (None, ""):
            ex["is_auto"] = "1"
        _quest_tick(d, "explore")
        return row

    row = state.mutate(apply, "Explore/start tt=%s"
                       % ((l1().get("explore_info") or {}).get("explore_time_type")))
    out = dict(row)
    out["next_time"] = int(row.get("end_time") or 0)
    state.log_note("Explore/start -> %s..%s area=%s guns=%s pets=%s"
                   % (row.get("start_time"), row.get("end_time"),
                      row.get("area_id"), row.get("gun_ids"), row.get("pet_ids")))
    return out


@handler("Explore/cancel")
def explore_cancel(uid, req):
    """提前返回（撤回探索）。响应走 **CheckONE 明文 ack** → 回 []。

    客户端契约（RequestExploreCancel::SuccessHandleData meta 95486 /
    VA 0x2b16bec 反汇编）：WWW::get_text → ConnectionController::CheckONE
    （只认 "[]"/"1"），**不解析 JSON 体** → 必须登记 gfserver.PLAIN_ACK_ROUTES
    并回 []。未注册时回 '#'+gzip 兜底对象 → CheckONE 失败 → 弹「程序运行错误！
    请重新登录！」（2026-10-14 实机首爆即此形态，crashlog 无 LitJson 异常）。
    成功回调本地动作：当前 ExploreAction.cancel_time=now、isActive(+0x24)=false、
    RefreshTeamStatus、is_auto 时 next = now + GetAutoStartTimeSpan()。

    服务端同口径改写：活动行写 cancel_time=now（客户端 ExploreAction::.ctor
    VA 0x2dde10c 对 cancel_time!=0 且 <end_time 的行把 end_time 钳成
    cancel_time → 立即非进行中）；撤回 = 放弃奖励，行留在 list 当历史，但
    Index/getExploreMail 与 settle_explore_return 都跳过（_explore_row_canceled）。
    pets 清空（宠物随队归来）；幂等：没有进行中行动时只回 []、不动盘。
    """
    now = state.now()
    if _explore_active_row(l1().get("explore_info") or {}, now) is None:
        state.log_note("Explore/cancel 无进行中行动（幂等）")
        return []

    def apply(d):
        ex = _explore_info(d)
        cur = _explore_active_row(ex, now)
        if cur is not None:
            cur["cancel_time"] = str(now)
        ex["end_time"] = now
        ex["next_time"] = now
        ex["pets"] = []
        if str(ex.get("is_auto") or "") not in ("", "0"):
            ex["next_explore_time"] = now + EXPLORE_AUTO_GAP
        return cur

    cur = state.mutate(apply, "Explore/cancel")
    state.log_note("Explore/cancel -> 撤回 start=%s area=%s"
                   % ((cur or {}).get("start_time"), (cur or {}).get("area_id")))
    return []


@handler("Explore/getEvent")
def explore_get_event(uid, req):
    """探索途中事件（{time:int}）→ {event_list:[{affair_id,affair_time}],
    next_time, is_prize}。event_list 交给 ExploreAffairArchive::DecodeAffairs
    （吃数组，元素键 affair_id/affair_time 都是 int）。"""
    since = int(req.get("time") or 0)
    now = state.now()
    ex = l1().get("explore_info") or {}
    row = _explore_active_row(ex, now)
    if row is None:
        rows = ex.get("list") or []
        row = rows[-1] if rows else {}
        if row and _explore_row_canceled(row):
            # 撤回的行不再产生中途事件（否则撤回后轮询会把已过事件全部弹出）
            row = {}
    events, next_time = [], 0
    for a in row.get("affairs") or []:
        t = int(a.get("affair_time") or 0)
        if t <= since:
            continue
        if t > now:
            next_time = t
            break
        events.append({"affair_id": int(a.get("affair_id") or 0),
                       "affair_time": t})
    if not next_time:
        next_time = int(row.get("end_time") or now)
    return {"event_list": events, "next_time": next_time, "is_prize": 0}


@handler("Index/getExploreMail")
def explore_get_reward(uid, req):
    """探索奖励领取（客户端类 RequestExploreGetReward，真实 URL = Index/getExploreMail）。
    空 body；响应 {get_list:[long,...], out:<package>}。

    2026-10-17 定案（储物柜打不开的根因）：奖励是**邮件**，类型 24（归来）/
    25（中途）。客户端打开储物柜时先数这两类未领取邮件，>0 才发本请求；
    响应 get_list 是**邮件 id**（RequestExploreGetReward::SuccessJsonHandleData
    VA 0x2b17ab4 逐项 get_Long 后从邮件字典 Remove），out 是合并后的奖品包。
    旧实现返回探索行的 start_time、且直接从行结算发奖 —— 邮件永不删除、
    柜子计数恒 0、奖励还会与邮件重复发。
    """
    def apply(d):
        # 先补结算（登录路径没跑过也能自愈），再把 24/25 邮件折成一包。
        settle_explore_return(d)
        settle_explore_midway(d)
        mails = mails_content()
        pend = [m for m in mails if isinstance(m, dict)
                and str(m.get("type")) in ("24", "25")
                and str(m.get("if_received")) != "1"]
        if not pend:
            return None
        pkg = _package()
        ids = []
        for m in pend:
            try:
                ids.append(int(m.get("id") or 0))
            except (TypeError, ValueError):
                continue
            _merge_package(pkg, _mail_row_package(m))
        _grant_package(d, pkg)
        pend_ids = {str(i) for i in ids}
        mails[:] = [m for m in mails if str(m.get("id")) not in pend_ids]
        return {"get_list": ids, "out": pkg}

    res = state.mutate(apply, "Index/getExploreMail")
    if res is None:
        return {"get_list": [], "out": _package()}
    _save_mails()
    state.log_note("Index/getExploreMail 领取 %d 封 out=%s"
                   % (len(res["get_list"]), json.dumps(res["out"], ensure_ascii=False)))
    return res


@handler("Explore/getMallList")
def explore_mall_list(uid, req):
    """探索（黑市）商店商品列表 —— 顶层**数组**，元素 {id 必需,
    num/n_time/start_time/end_time/icon 可选}（契约见本节顶部注释）。

    行取自服务端 stc/explore_mall.json（内容 = 客户端 5055 表逐行），所以每个
    id 都能命中客户端本地黑市表；**发全表**是因为客户端对没覆盖到的 id 既不隐藏
    也不删除（只有 type 0/2 会被 RemoveAll 剔除），漏发一行就是那一行卡片 NRE。

    num 回的是**已购总数**（客户端买成功后会自己 num += 购买数，服务端别重复
    累加；QuickPurchaseBox 用 GetBuyCountMax()-num 算剩余可买数，所以要发已购数）。

    n_time 分两种口径（2026-10-14 实机验收返修）：type==2 行的 n_time 同时被**两处**
    读，语义必须同时对：
      · 点击闸门（ExchangeShopItemController::OnClickShowQuickPurchaseBox
        VA 0x369c758：0x369cb6c `cmp w8,#2`/`cset w21,eq` → 0x369cbb4
        `csel x8,x9,x8,ne` 选 +0x5c(n_time) 还是 +0x64(d_end_time) →
        0x369cbd8 `cmp w20,w0`(GameData::GetCurrentTimeStamp) → 0x369cbdc
        `b.le` 跳 0x369cd68：lang id 0x7c72=31858 → LightMessageTips
        「错过兑换时限」什么都不发）。所以 type==2 行 n_time 必须 **> now**，
        否则点价格条只弹「错过兑换时限」、不发 Explore/buy。
      · RemoveAll 剔除谓词（b__0 VA 0x2b1885c：n_time != -1 && n_time < now
        → 剔除）——未来时间戳同样不满足 `< now`，所以两个判据同时满足。
    其余 type 行点击闸门读的是 d_end_time（下面发 now+SPAN，未来，不会过期），
    n_time 发 "-1"（永不失效的哨兵，非 type2 行没有别的读者）。
    """
    bought = (l1().get("explore_info") or {}).get("mall_bought") or {}
    now = state.now()
    out = []
    for r in _explore_mall_shelf():
        mid = int(r["id"])
        keep = (str(r.get("type")) == "2")
        out.append({
            "id": mid,
            "num": int(bought.get(str(mid)) or 0),
            "n_time": (str(now + EXPLORE_MALL_SPAN) if keep
                       else EXPLORE_MALL_NO_EXPIRE),
            "start_time": str(now - 86400),
            "end_time": str(now + EXPLORE_MALL_SPAN),
        })
    return out


@handler("Explore/buy")
def explore_buy(uid, req):
    """黑市购买 {mall_id, cost?, num} → 扣费 + 发奖 + 配额记账。

    请求口径（ExploreMall::RequestExchangeGoods VA 0x2de7ebc）：mall_id 取行 id；
    num 是弹窗步进器选的购买数；cost 只有本地行 type==4 时才写（值是行的 tag），
    服务端不依赖它 —— 价格以服务端镜像表的 cost 列为准，**多段代价逐段扣**。
    响应 {status:1, prize:[package,...]}：客户端 RequestExchangeHandle（VA 0x2de81c4）
    先看 status==1，再逐项 Package::GetPackage 合并进该行 package；status!=1 弹
    连接失败框。客户端买成功自己 num += exchangeNum，服务端不要重复累加。
    """
    mid = int(req.get("mall_id") or 0)
    try:
        num = max(1, int(req.get("num") or 1))
    except (TypeError, ValueError):
        num = 1
    row = _explore_mall_by_id().get(mid)
    if row is None:
        state.log_note("Explore/buy 未知 mall_id=%s（客户端本地表里没有）" % mid)
        return {"status": 0, "prize": []}
    cost = _explore_mall_cost(row)
    quota = int(row.get("quota") or 0)
    prize_id = str(row.get("prize_id") or "0")

    def apply(d):
        ex = _explore_info(d)
        got = dict(ex.get("mall_bought") or {})
        have = int(got.get(str(mid)) or 0)
        if quota > 0 and have + num > quota:
            return None
        if cost:
            need = {}
            for iid, each in cost:                 # 多段代价（'a-1|b-2'）逐段累加
                need[iid] = need.get(iid, 0) + each * num
            for iid in sorted(need):
                if _item_num(d, iid) < need[iid]:
                    return None
            for iid in sorted(need):
                state.add_item(d, iid, -need[iid])
        pkg = _prize_package(prize_id)
        _grant_package(d, pkg)
        got[str(mid)] = have + num
        ex["mall_bought"] = got
        return pkg

    pkg = state.mutate(apply, "Explore/buy mall_id=%s x%d cost=%s"
                       % (mid, num, cost))
    if pkg is None:
        return {"status": 0, "prize": []}
    state.log_note("Explore/buy mall_id=%s x%d -> %s"
                   % (mid, num, json.dumps(pkg, ensure_ascii=False)))
    return {"status": 1, "prize": [pkg]}


# ================================================== 兵棋 FlightChess（问题 6）
# 「点击兵棋后界面错误显示」的链路（2026-10-13 侦察：方法体在磁盘上是密文，
# 按 .so 文件 VA 从进程内存 dump 后反汇编得到；VA 均指 .so 文件偏移）：
#
# 1) 客户端点兵棋 → POST Index/guildGetGameSign（body `{}`，requests.log
#    130273-130275 实证）。响应由 RequestSocketGetSessionKey.
#    SuccessJsonHandleData（meta 95767 / VA 0x262f128）逐键读：
#      gateway_url (string, **必需**) —— 纯文本 "ip:port"，**无 scheme**；
#        缺失或空 → NDebug::LogError("缺少字段gateway_url")，ip/port 保持
#        ("", 0)，随后照样走 SocketHelper.Connect → DelayConnect 里
#        BeginConnect 前 NRE → 客户端自杀（logs/crashlog.txt 2026-10-13
#        08:51:39 实证）。取值方式：mov w8,#0x3a → String::Split(':') →
#        parts[0]=ip，parts[1]=Convert::ToInt32=port。
#      sessionKey (string, 可选) → RequestSocketGetSessionKey+0x48 →
#        C_VerifySession.Sessionkey
#      guid       (int64,  可选) → +0x50 → GameData 静态 +0xc38 →
#        C_VerifySession.Uid
#    地址必须让模拟器里的客户端连得上：MuMu 的 QEMU SLIRP 里 guest 用
#    10.0.2.2 打宿主机回环（HTTP 全链就是这么走的，requests.log 实证；
#    实测 `nc 10.0.2.2 19711` 在服务端记到 peer=127.0.0.1），
#    chess_gateway.py 监听 0.0.0.0:19711 同时覆盖回环与外部网卡。
CHESS_GATEWAY = "10.0.2.2:19711"


def _chess_guid(uid):
    """C_VerifySession.Uid 的来源：客户端用 LitJson get_Long 读 guid。

    本地移植没有官方 guid 分配，直接用 uid 的数字（非数字 uid 退化成稳定的小整数，
    保证同一账号每次进大厅拿到同一个 guid）。
    """
    try:
        return int(str(uid))
    except (TypeError, ValueError):
        return abs(hash(str(uid))) % 1000000


@handler("Index/guildGetGameSign")
def guild_get_game_sign(uid, req):
    """兵棋 socket 网关凭据（键集/格式见上方注释）。"""
    return {"gateway_url": CHESS_GATEWAY,
            "sessionKey": "gfserver-chess-%s" % uid,
            "guid": _chess_guid(uid)}


# ---------------------------------------------------------------- 兵棋（Chess）
#
# 契约（2026-10-14 侦察：运行时 dump 反汇编 + 进程内存读 RequestUrls 静态槽）：
#   · 票 = **道具 53**：FlightChessGasha::get_ticketCount → GameData::GetItem(0x35)。
#     单抽成本 = 5146 gasha_cost_ensure 第 1 个数（本档 "20,4500" → 20，十连 200）；
#     客户端本地也按这个数扣（前次笔记「本地扣 10 票」是误读，已更正）。
#   · Chess/gashaDraw（RequestUrls+0xdd8）请求 {"draw_param":1|10}；响应
#     {ticket_cost:int, result:[Int...]}，result 元素 = StcChess_gasha_reward(5179)
#     行 id；客户端按行的 rewardType（item_ids 非空→0(item)/gift 非空→1(gift)/
#     否则→2(prize)）分派，**只有 2 才读 reward_index_{i}**（字符串键名
#     'reward_index_{0}' 由 String::Format 拼出，VA 0x345ca18）；
#     type 列==1 的行会被客户端塞进 acquiredBonus（0x345cc00-0x345ccb8）
#     → 服务端 Chess/index 的 acquired_bonus 必须与它同步。
#     注意：**chess_gasha 不是响应键**，它是 Package::GetPackage 的 source 参数
#     （函数体内与字面量 'Mall' 比较）。
#   · Chess/exchangeReward（+0xde0）：body {"reward_id": 5179 行 id}；响应
#     **必须含 'prize' 键**（唯一成功判据 JsonData::Contains('prize')），客户端
#     本地按该行 tickets_num 扣票。兑换页只列 type==1 且 tickets_num>=1 的行
#     （本档 id 1 + 18..25）。
#   · Chess/setTeam（+0xdb0）body {"team_id":N,"guns":[{member_id,gun_id,skin,
#     chess_chip_id,chess_gun_type}]}（实测每次只带改动的那一个 member）。
#   · Chess/index（+0xda8）→ ChessUserInfo::DecodeUserData（VA 0x37b0cd4）：
#     chess_info{chess_score/max_chess_score/tutorial 必需（get_Int 无 Contains）、
#     ticket_daily_num/ticket_daily_refresh_time/ticket_cost 可选、
#     acquired_bonus **必须是字符串**（按 ',' 切后逐个 Int32 解析）}；
#     team_list 元素 7 键**全为 Int**（PlayerChessData::.ctor VA 0x3790484）：
#     user_id/team_id/member_id/gun_id/skin/chess_chip_id/chess_gun_type。
CHESS_TICKET_ITEM = 53           # 票 = 道具 53
CHESS_TEAM_KEY = "chess_team"    # L1 自定键：{"队伍id":[成员行...]}
CHESS_ACQ_KEY = "chess_gasha_acquired"   # 已获得（acquired_bonus 的真相源）
CHESS_DAILY_KEY = "chess_ticket_daily"   # {"time":上次刷新,"num":剩余每日票}
CHESS_DEFAULT_DAILY_GRANT = 100  # 本地移植口径（官方时间票公式未解析，见 remaining）
CHESS_TEAM_MAX = 5               # 5146 chess_team_num
CHESS_MEMBER_MAX = 8             # 5146 chess_member_num
# 默认芯片：客户端自己 setTeam 用的就是 20101（requests.log:132073
# `{"team_id":1,"guns":[{"member_id":1,"gun_id":1,"skin":0,"chess_chip_id":20101,
# "chess_gun_type":1}]}`），且 20101 在 data/stc/chess_chip.json 里存在
# （code 'GunSkill_1'）。之前默认给 0 —— 表里没有 id=0 的芯片，
# 实战时报 `PlayerChessData.get_code() NRE`（crashlog 2026-10-14 08:05:04
# GenerateAllChesses ← OnGetResponseChessInfo）。
CHESS_DEFAULT_CHIP = 20101


def _chess_cfg(name, default=""):
    """data/stc/chess_game_config.json（5146 投影，行 = [id, parameter_name,
    parameter_type, parameter_value]）→ parameter_value。"""
    try:
        t = stc("chess_game_config")
    except OSError:
        return default
    rows = t.get("rows") if isinstance(t, dict) else t
    for r in rows or []:
        if len(r) >= 4 and str(r[1]) == name:
            return r[3]
    return default


def _chess_ticket_cost():
    """单抽消耗（5146 gasha_cost_ensure 第 1 个数，本档 20；十连 = ×10）。"""
    head = str(_chess_cfg("gasha_cost_ensure", "20,4500")).split(",")[0].strip()
    return int(head) if head.isdigit() and int(head) > 0 else 20


def _chess_gasha_table():
    """data/stc/chess_gasha_reward.json（5179）→ {id: 行}。列：
    [id, item_ids, gift, prize_id, type, tickets_num]。"""
    try:
        t = stc("chess_gasha_reward")
    except OSError:
        return {}
    rows = t.get("rows") if isinstance(t, dict) else t
    out = {}
    for r in rows or []:
        out[int(r[0])] = r
    return out


def _chess_gasha_kind(row):
    """rewardType：item_ids 非空→0(item)、gift 非空→1(gift)、否则→2(prize)。"""
    if str(row[1] or "").strip():
        return 0
    if str(row[2] or "").strip():
        return 1
    return 2


def _chess_pool():
    """可抽的 5179 行：默认只取 item/gift 行（rewardType 0/1）。

    prize 行需要 reward_index_{i} 里那份 package，而 Package::GetPackage 的
    内层键/类型没有逐键核死（客户端 get_Long 读到 string 会抛
    InvalidCastException）——按侦察建议先不发。L1 `chess_gasha_pool`（id 数组）
    可显式覆盖奖池（含 prize 行时自己承担 package 形状风险）。"""
    tbl = _chess_gasha_table()
    want = l1().get("chess_gasha_pool")
    if isinstance(want, list) and want:
        return [tbl[int(i)] for i in want
                if str(i).lstrip("-").isdigit() and int(i) in tbl]
    return [r for r in tbl.values() if _chess_gasha_kind(r) != 2]


def _chess_grant_gift(d, gid, num):
    """礼物入账（gift_with_user_info 行 {item_id, number}，与 _gift_consume 同形）。"""
    gifts = d.setdefault("gift_with_user_info", [])
    for r in gifts:
        if isinstance(r, dict) and str(r.get("item_id")) == str(gid):
            r["number"] = str(int(r.get("number") or 0) + int(num))
            return r
    row = {"item_id": str(gid), "number": str(int(num))}
    gifts.append(row)
    return row


def _chess_row_package(row):
    """5179 行 → package（键集与官方 ex_prize 样本同形，17 键全给）。

    item 行 → item_ids；gift 行 → gift；prize 行 → 从 prize_info 投影补四资源/枪/道具。
    **绝不能回空对象**：客户端 Package::GetPackage 第一件事就是 get_Item(0)，
    空对象抛 ArgumentOutOfRangeException（crashlog 20:33:40
    FlightChessLobbyGashaExchangeItem.RequestDrawRewardHandle 就是这条）。"""
    p = _package()
    kind = _chess_gasha_kind(row)
    if kind == 0:
        p["item_ids"] = str(row[1] or "")
    elif kind == 1:
        p["gift"] = str(row[2] or "")
    else:
        _merge_package(p, _prize_package(str(row[3] or "0")))
    return p


def _chess_grant_row(d, row):
    """把一条 5179 行发进玩家账：item_ids → 道具、gift → 礼物、
    prize 行（rewardType 2）→ 按 prize_info 组包发（_prize_package 的 7 列投影：
    四资源/枪/道具）。prize 行默认不进抽奖池（见 _chess_pool），但兑换页里
    id 18..25 全是 prize 行，兑换时必须真发奖。"""
    for iid, cnt in _item_chunks(row[1]):
        if iid:
            state.add_item(d, iid, cnt)
    for gid, cnt in _item_chunks(row[2]):
        if gid:
            _chess_grant_gift(d, gid, cnt)
    if _chess_gasha_kind(row) == 2 and int(row[3] or 0) > 0:
        _grant_package(d, _prize_package(str(row[3])))


def _chess_default_members(team_id=1):
    """默认 8 人编队：5146 default_gun 的第 1 组（枪种 1 的 8 把，本档 id 1..8），
    skin 0、chess_chip_id 0、chess_gun_type 1（与侦察给的可用样例同口径）。"""
    guns = []
    try:
        g = stc("chess_default_gun")
    except OSError:
        g = {}
    if isinstance(g, dict):
        bt = g.get("by_gun_type")
        if isinstance(bt, dict):
            guns = [int(x) for x in (bt.get("1") or [])]
    if not guns:
        guns = [1, 2, 3, 4, 5, 6, 7, 8]
    return [{"member_id": i + 1, "gun_id": guns[i], "skin": 0,
             "chess_chip_id": CHESS_DEFAULT_CHIP, "chess_gun_type": 1}
            for i in range(min(CHESS_MEMBER_MAX, len(guns)))]


def _chess_team(d, team_id):
    """L1 chess_team 里该队的成员行；空/缺失时**填默认 8 人**（持久化）。
    顺手把 chip=0 的旧行补成 CHESS_DEFAULT_CHIP（表里没有 id=0 的芯片）。"""
    teams = d.get(CHESS_TEAM_KEY)
    if not isinstance(teams, dict):
        teams = d[CHESS_TEAM_KEY] = {}
    key = str(team_id)
    rows = teams.get(key)
    if not isinstance(rows, list) or not rows:
        rows = _chess_default_members(team_id)
        teams[key] = rows
    else:
        for m in rows:
            if not isinstance(m, dict):
                continue
            try:
                if int(m.get("chess_chip_id") or 0) <= 0:
                    m["chess_chip_id"] = CHESS_DEFAULT_CHIP
            except (TypeError, ValueError):
                m["chess_chip_id"] = CHESS_DEFAULT_CHIP
    return rows


def _chess_team_list(d):
    """Chess/index 的 team_list：每个元素 7 键全 Int。

    **team_id=0 是「默认梯队」的 8 个槽**（2026-10-14 侦察）：编成页页签点进去走
    FlightChessFormationController::ClickPage → InitTeam(page)（活体 vtable
    [klass+0x258]=VA 0x2587f20）→ ChessUserInfo::GetOrCreateTeamAt(page)，而
    ChessUserTeamList 的字典只由 DecodeTeamList 按 member.team_id 分组填充
    （0 不过滤）；未命中就新建 0 人空队 ⇒ 8 个空槽。所以这里必须发 team_id=0 的
    8 行（内容与梯队 1 同形，落 L1 chess_team["0"]）；第 1 队总是给（空则默认 8
    人），2..CHESS_TEAM_MAX 队只在 L1 里存在时才给（别凭空造空队）。

    注：默认梯队在客户端是**只读**的（get_isDefaultFormation 即 page==0，
    SelectGunType/SelectSkin 只会弹「抱歉默认梯队无法编辑」id 280127）——补数据
    能让它显示，但改不了它的可编辑性（见 remaining）。
    """
    uid = state.ui(d).get("id")
    try:
        uid_i = int(uid or 0)
    except (TypeError, ValueError):
        uid_i = 0
    teams = d.get(CHESS_TEAM_KEY) if isinstance(d.get(CHESS_TEAM_KEY), dict) else {}
    out = []
    for tid in range(0, CHESS_TEAM_MAX + 1):
        if tid not in (0, 1) and str(tid) not in teams:
            continue
        for m in _chess_team(d, tid):
            out.append({"user_id": uid_i, "team_id": int(tid),
                        "member_id": int(m.get("member_id") or 0),
                        "gun_id": int(m.get("gun_id") or 0),
                        "skin": int(m.get("skin") or 0),
                        "chess_chip_id": int(m.get("chess_chip_id") or 0),
                        "chess_gun_type": int(m.get("chess_gun_type") or 0)})
    return out


def _chess_daily(d):
    """票的每日刷新（本地移植口径）：每满 86400s 往**道具 53** 里补 CHESS_DAILY_GRANT
    张，并把状态写回 L1。返回 (剩余每日票, 上次刷新时间)。

    官方的时间票换算（FlightChessGasha::SetTicketCount，6 参）语义未解析（见
    remaining），这里让 ticket_daily_num/ticket_daily_refresh_time 与实物
    （道具 53）自洽：刷新点 = 服务端补票时刻，剩余 = 本次补的量。"""
    st = d.get(CHESS_DAILY_KEY)
    if not isinstance(st, dict):
        st = d[CHESS_DAILY_KEY] = {}
    now = state.now()
    try:
        last = int(st.get("time") or 0)
    except (TypeError, ValueError):
        last = 0
    grant = l1().get("chess_daily_grant")
    try:
        grant = int(grant)
    except (TypeError, ValueError):
        grant = CHESS_DEFAULT_DAILY_GRANT
    if now - last >= 86400:
        state.add_item(d, CHESS_TICKET_ITEM, grant)
        st["time"] = str(now)
        st["num"] = str(grant)
    try:
        return int(st.get("num") or 0), int(st.get("time") or 0)
    except (TypeError, ValueError):
        return 0, 0


@handler("Chess/gashaDraw")
def chess_gasha_draw(uid, req):
    """兵棋扭蛋机抽奖（{"draw_param": 1|10}）。

    扣票（道具 53，单抽 5146 gasha_cost_ensure=20 / 十连 200，与客户端本地
    扣票同源）→ 从 5179 抽 → 发奖（item/gift 直接入账；prize 行不进默认奖池）。
    响应 {ticket_cost:int, result:[行id...]}；票不够时回 result:[]（不扣票）。
    """
    import random
    draw = int(req.get("draw_param") or 1)
    draw = 10 if draw >= 10 else 1
    cost = _chess_ticket_cost() * draw

    def apply(d):
        if _item_num(d, CHESS_TICKET_ITEM) < cost:
            return None
        pool = _chess_pool()
        if not pool:
            return None
        state.add_item(d, CHESS_TICKET_ITEM, -cost)
        picks = [random.choice(pool) for _ in range(draw)]
        acq = [int(x) for x in (d.get(CHESS_ACQ_KEY) or [])
               if str(x).lstrip("-").isdigit()]
        for r in picks:
            _chess_grant_row(d, r)
            if str(r[4]) == "1" and int(r[0]) not in acq:
                acq.append(int(r[0]))         # type==1 → 客户端同口径记 acquiredBonus
        d[CHESS_ACQ_KEY] = sorted(set(acq))
        return [int(r[0]) for r in picks]

    res = state.mutate(apply, "Chess/gashaDraw param=%s cost=%d" % (draw, cost))
    if res is None:
        state.log_note("Chess/gashaDraw 票不足或奖池为空（需 %d，有 %d）"
                       % (cost, _item_num(l1(), CHESS_TICKET_ITEM)))
        return {"ticket_cost": cost, "result": []}
    state.log_note("Chess/gashaDraw x%d -> %s" % (draw, res))
    resp = {"ticket_cost": cost, "result": res}
    # 抽到 prize 行（rewardType 2）时必须按**下标**给 reward_index_{i}：
    # 客户端拿不到这个键就会用空 JsonData 进 Package::GetPackage → get_Item(0)
    # → ArgumentOutOfRangeException（实机 crashlog 20:33:40 定案）。默认奖池
    # 不含 prize 行，这里只是兜底（L1 chess_gasha_pool 覆盖奖池时用得上）。
    tbl = _chess_gasha_table()
    for i, rid in enumerate(res):
        row = tbl.get(int(rid))
        if row is not None and _chess_gasha_kind(row) == 2:
            resp["reward_index_%d" % i] = _chess_row_package(row)
    return resp


@handler("Chess/exchangeReward")
def chess_exchange_reward(uid, req):
    """往期奖励兑换（{"reward_id": 5179 行 id}）。

    客户端契约（FlightChessLobbyGashaExchangeItem::RequestDrawRewardHandle
    VA 0x345f028，运行中 dump 后反汇编）：
      · 唯一成功判据 = 响应 `Contains("prize")`（0x345f0d0-0x345f0dc）。缺少该键
        走 0x345f3c4 分支：只 LightMessageTips(GetLang(70019)) 然后 ret，
        **不标已拥有、不扣本地票**。所以失败/已拥有必须回**不含 'prize'** 的对象
        （如 {"status": 0}）——旧口径回 {"prize": _package()} 会让客户端照样
        data.isGot=1 + acquiredBous.Add(id) + ticketCount-=3000（误标来源之一）。
      · 成功分支只取 `jsonData["prize"]` 交给 Package::GetPackage（source
        'chess_gasha'）；**绝不能是空对象**：GetPackage 第一件事是 get_Item(0)
        （VA 0x2794344）→ ArgumentOutOfRangeException（crashlog 20:33:40 定案）。
        所以成功回 _chess_row_package(row)（17 键全给 + 制服对象数组）。
      · 与包内容无关的本地副作用：isGot=1、acquiredBous.Add(row.id)、
        ticketCount -= row.tickets_num（服务端权威扣票见下）。
    已拥有拦截：rid 已在 chess_gasha_acquired（页面 acquired_bonus 的真相源）→
    不扣票、回 {"status": 0}（客户端只会弹提示）。
    """
    rid = req.get("reward_id")
    try:
        rid = int(rid or 0)
    except (TypeError, ValueError):
        rid = 0
    row = _chess_gasha_table().get(rid)

    def apply(d):
        if row is None or str(row[4]) != "1":
            return None                       # 只允许兑换页列出的行（type==1）
        acq = [int(x) for x in (d.get(CHESS_ACQ_KEY) or [])
               if str(x).lstrip("-").isdigit()]
        if rid in acq:
            return None                       # 已拥有：不扣票、不重复发奖
        need = int(row[5] or 0)
        if need <= 0 or _item_num(d, CHESS_TICKET_ITEM) < need:
            return None
        state.add_item(d, CHESS_TICKET_ITEM, -need)
        _chess_grant_row(d, row)
        acq.append(rid)
        d[CHESS_ACQ_KEY] = sorted(set(acq))
        return need

    need = state.mutate(apply, "Chess/exchangeReward reward_id=%s" % rid)
    if need is None:
        state.log_note("Chess/exchangeReward 失败 reward_id=%s（已拥有/行不存在/"
                       "非 type1/票不足）" % rid)
        return {"status": 0}                  # 不含 'prize'：客户端不标已拥有
    state.log_note("Chess/exchangeReward reward_id=%s 扣票 %d" % (rid, need))
    return {"prize": _chess_row_package(row)}


@handler("Chess/index")
def chess_index(uid, req):
    """大厅入口的用户信息（FlightChessSystemManager.RequestUserInfo →
    RequestFlightChessIndex，RequestUrls+0xda8 = "Chess/index"）。

    响应由 ChessUserInfo.DecodeUserData（meta 141216 / VA 0x37b0cd4，运行时
    解密后反汇编）解析，逐键如下：
      jsonData["chess_info"]            —— 对象；为 null 只走
                                           NDebug::LogOrange("jsonInfo null")
                                           兜底分支（不抛异常）
        ├ "chess_score"                 get_Int（**无 Contains 保护**，必需）
        ├ "max_chess_score"             get_Int（**无保护**，必需）
        ├ "tutorial"                    get_Int（**无保护**，必需）
        ├ "ticket_daily_num"            Contains 保护 + get_Int
        ├ "ticket_daily_refresh_time"   Contains 保护 + get_Int
        ├ "ticket_cost"                 Contains 保护 + get_Int
        └ "acquired_bonus"              Contains 保护 + **get_String**
                                        （不是数组：直接喂
                                         FlightChessGasha::InitDynamicData 的
                                         第 4 个 string 形参；缺键时该寄存器里
                                         残留的是上一个 JsonData 对象，所以
                                         **必须回字符串**，不能省键）
      jsonData["team_list"]             get_Item（无 Contains）→
                                        ChessUserTeamList.DecodeTeamList
                                        （meta 141225 / VA 0x37b1118）：
                                        为 null（0x37b11c4 cbz x21）或
                                        get_IsArray 为假（0x37b11d4）都直接
                                        返回，元素按 PlayerChessData..ctor
                                        （VA 0x3790484，7 键全 get_Int）解析。

    本地移植口径（2026-10-14 改）：team_list 从 L1 `chess_team`（Chess/setTeam 落库）
    组出，空队按 5146 default_gun 第 1 组预填 8 人（编成页不再空白）；**并补发
    team_id=0 的 8 行**（编成页「默认梯队」页签的槽位只认 team_id=0，见
    _chess_team_list 注释）；
    ticket_cost 取 5146 gasha_cost_ensure（20）；ticket_daily_num /
    ticket_daily_refresh_time 与「每日补票到道具 53」自洽；acquired_bonus 与
    抽奖/兑换写下的 chess_gasha_acquired 同步（逗号分隔的 5179 行 id）。
    """
    def apply(d):
        num, ts = _chess_daily(d)
        teams = _chess_team_list(d)          # 顺带把默认队持久化
        acq = sorted({int(x) for x in (d.get(CHESS_ACQ_KEY) or [])
                      if str(x).lstrip("-").isdigit()})
        return num, ts, teams, acq

    num, ts, teams, acq = state.mutate(apply, "Chess/index 日常刷新")
    return {
        "chess_info": {
            "chess_score": 0,
            "max_chess_score": 0,
            "tutorial": 1,          # 1 = 教程已完成，别把玩家拖进新手流程
            "ticket_daily_num": int(num),
            "ticket_daily_refresh_time": int(ts),
            "ticket_cost": _chess_ticket_cost(),
            "acquired_bonus": ",".join(str(x) for x in acq),
        },
        "team_list": teams,
    }


@handler("Chess/log")
def chess_log(uid, req):
    """大厅「记录」页的对局记录列表。

    实机实证（2026-10-13 11:20 点「记录」→ POST Chess/log body
    `{"chess_log_id":0}` → 当时未注册兜底 → crashlog）：
      InvalidOperationException: The JsonData instance has to be initialized
      first / LitJson.JsonData.EnsureCollection / get_Count /
      RequestFlightChessGetUserRecordInfo.SuccessJsonHandleData

    解析逻辑（meta 95789 / VA 0x2b23914，磁盘明文）：
      jsonData["chess_log_with_user"]   get_Item（**无 null 保护**，
                                        0x2b23a80；取不到就 NRE）
        → get_Count（0x2b23a98，EnsureCollection：**必须是数组或对象**，
                    否则抛上面那条异常）
        → Count>=1 时逐元素 new ChessRecordInfo(elem)
    本地移植没有对局记录 → 空数组（Count=0，循环不执行，页面显示空列表）。
    """
    return {"chess_log_with_user": []}


@handler("Chess/getLogInfo")
def chess_get_log_info(uid, req):
    """「记录」页点开某一场的详情（RequestFlightChessGetUserRecordDetailInfo）。

    解析逻辑（meta 95792 / VA 0x2b233a4，磁盘明文）与 Chess/log 同构：
      jsonData["chess_log_info"] → get_Item → get_Count → 逐元素
      new ChessRecordInfo(elem)。空数组 = 没有这条详情。
    """
    return {"chess_log_info": []}


@handler("Chess/getUserInfo")
def chess_get_user_info(uid, req):
    """按 uid 拉玩家详情（FlightChessData.RequestPlayerUserInfoDetail →
    RequestFlightChessGetUserInfo，RequestUrls+0xdc0 = "Chess/getUserInfo"）。

    解析逻辑（meta 95786 / VA 0x2b23010，磁盘明文）：
      **根必须是集合**（0x2b23090 cbz x19 → 0x2b2309c 直接 get_Count）：
        n = jsonData.Count
        for i in 0..n-1:
            elem = jsonData[i]                     // 0x2b230cc
            uid  = elem["user_id"]（get_Long）      // 0x2b230e8/0x2b23100
            user = FlightChessData.GetUserByUid(uid)   // 取不到就 NRE
            user.DecodeDetailInfo(elem)
      空数组 → Count=0 → 不进入循环（本地移植没有其它玩家数据）。
    """
    return []


@handler("Chess/setTeam")
def chess_set_team(uid, req):
    """编队保存（FlightChessFormationController.SetTeamRequest →
    RequestFlightChessSetTeam，RequestUrls+0xdb0 = "Chess/setTeam"）。

    响应走的是 RequestFlightChessSetTeam.SuccessHandleData（meta 95780 /
    VA 0x2b24634，**不是** SuccessJsonHandleData）：
      WWW::get_text → ConnectionController::CheckONE（0x2b246ec）→ 再把
      请求自带的 teamId/team 应用到 FlightChessData.userInfo。
    与 Gun/teamGun 同口径：载荷必须**不 gzip、不带 '#'**，客户端解密后
    要求结果 == "[]"。⇒ 本端点已登记进 gfserver.PLAIN_ACK_ROUTES
    （见那里的注释），这里回 `[]` 即「ack 成功」。

    持久化（2026-10-14 加）：请求里的成员按 member_id 并入 L1 `chess_team`
    （实测每次只带改动的那一个 member：mission_bodies.log:9847
    `{"team_id":1,"guns":[{"member_id":1,"gun_id":1,...}]}`），其余槽保留；
    Chess/index 的 team_list 就从这里读。
    """
    tid = req.get("team_id")
    try:
        tid = int(tid or 1)
    except (TypeError, ValueError):
        tid = 1
    guns = req.get("guns") or []
    if not isinstance(guns, list):
        guns = []

    def apply(d):
        rows = _chess_team(d, tid)
        for g in guns:
            if not isinstance(g, dict):
                continue
            try:
                mid = int(g.get("member_id") or 0)
            except (TypeError, ValueError):
                continue
            if mid <= 0:
                continue
            upd = {"member_id": mid,
                   "gun_id": int(g.get("gun_id") or 0),
                   "skin": int(g.get("skin") or 0),
                   "chess_chip_id": int(g.get("chess_chip_id") or 0),
                   "chess_gun_type": int(g.get("chess_gun_type") or 0)}
            for i, r in enumerate(rows):
                if int(r.get("member_id") or 0) == mid:
                    rows[i] = upd
                    break
            else:
                rows.append(upd)
        return len(rows)

    n = state.mutate(apply, "Chess/setTeam team=%s guns=%d" % (tid, len(guns)))
    if guns:
        state.log_note("Chess/setTeam team=%s 落库 %d 人（共 %d 人）"
                       % (tid, len(guns), n))
    return []


# ---------------------------------------------------------------- 战争剧场（Theater）
#
# 客户端契约（本轮静态取证；**未上实机**，逐条证据写在各 handler docstring）：
#   · 路由槽位：tools/_simrecon_requrls_map.out:329-346，static+0xa50..0xad8
#     共 17 条 'Theater/*' 字面量（本轮 grep 实跑）。
#   · 信封判据：Request 类的回调后缀 SuccessHandleData ⇒ 明文 ack（回 []，
#     进 PLAIN_ACK_ROUTES）；SuccessJsonHandleData ⇒ 标准 '#'+gzip JSON 信封。
#   · L1 现状（server/content/player/l1.json 实读）：theater_exercise_info =
#     {"theater_construction_info": []}、theater_with_user_info = []；且
#     data/stc/ 下**没有任何 theater 静态表**（本轮 ls 实跑）⇒ 本段只回
#     「结构合法的空骨架 + 已实证键的回显」，不造数值、不造奖励。
#
# 接线：本段 9 条明文 ack 需由接线脚本统一写进 gfserver.PLAIN_ACK_ROUTES
# （本 ask 不改 gfserver.py）；各 handler 已调 _ensure_plain_ack（运行时也生效）：
#   Theater/startTheaterBattle  Theater/team          Theater/teams
#   Theater/vote                Theater/startTheaterExercise
#   Theater/finishExercise      Theater/abortExercise  Theater/withdrawExercise
#   Theater/makeConstruction

THEATER_INFO_KEY = "theater_exercise_info"
THEATER_USER_KEY = "theater_with_user_info"


def _theater_block(d):
    """取 L1 的 theater_exercise_info（dict）；类型不符就换成空 dict。

    只在 state.mutate 的 apply 里调用（会写 d）；只读路径请直接用
    `d.get(THEATER_INFO_KEY)` 判类型，避免 load() 出来的临时对象被误当已落盘。
    """
    blk = d.get(THEATER_INFO_KEY)
    if not isinstance(blk, dict):
        blk = {}
        d[THEATER_INFO_KEY] = blk
    return blk


def _theater_num(src, key, default=0):
    """从 dict 取整数标量（字符串 / 浮点口径都吃）；缺失或坏值回 default。"""
    try:
        v = (src or {}).get(key)
        if v is None or v == "":
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _theater_container(blk, key, kind):
    """从 theater_exercise_info 取容器：kind='list' 要 list、'dict' 要 dict。

    类型不符或缺失时回同类**空**容器（不造元素、不造键）。
    """
    v = (blk or {}).get(key) if isinstance(blk, dict) else None
    if kind == "list":
        return v if isinstance(v, list) else []
    return v if isinstance(v, dict) else {}


def _theater_rows(d):
    """theater_with_user_info 归一成 [dict,…]（L1 里是数组，兼容单 dict 形态）。"""
    raw = d.get(THEATER_USER_KEY)
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    return []


@handler("Theater/startTheaterBattle")
def theater_start_battle(uid, req):
    """战争剧场开战。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:330 `static+0xa58
        'Theater/startTheaterBattle'`；
      · 信封：probe.py requrl 95495 输出 RequestUrls+#0xa58 →
        RequestTheaterBattleStart.Request；该类方法表为 Request/SuccessHandleData
        （findmethod.py RequestTheater 列表，meta 95495/95496）⇒ SuccessHandleData
        后缀 ⇒ 明文 ack，回 "[]"；
      · 请求键：keyscan 95495 --all → 'theater_teams' / 'squads' / 'if_fairy'
        （其余为 '...' 噪声）。
    请求键：theater_teams / squads / if_fairy。
    响应键：无（CheckONE 只校验原文 "[]"）。
    落账：**不动盘**——开战会话的账本结构（敌方行 / 点位 / 剩余场次）没有任何
    实证，造一套只会在 endTheaterBattle 里对不上；这里只留痕。
    """
    _ensure_plain_ack("Theater/startTheaterBattle")
    state.log_note("Theater/startTheaterBattle req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return []


@handler("Theater/team")
def theater_team(uid, req):
    """战争剧场编队保存。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:329 `static+0xa50 'Theater/team'`；
      · 信封：对应类 RequestSaveTheaterTeam（symmap.tsv：Request meta 95489 /
        SuccessHandleData meta 95490）⇒ 明文 ack；
      · 请求键：**取证失败**——keyscan 95489 --all 只出 '.usm' 噪声，lit_slot
        --scan 95489 无输出（reloc 未覆盖该方法的字面量槽）⇒ 不知道要存什么。
    请求键：无实证（见上）。
    响应键：无。
    落账：**不动盘**——不知道队伍行的键名与形状，写进去只会污染 L1 且
    下一轮 Theater/data 回不出来；等实机抓到请求体再补。
    """
    _ensure_plain_ack("Theater/team")
    state.log_note("Theater/team 请求（请求键未实证，不落账）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return []


@handler("Theater/teams")
def theater_teams(uid, req):
    """战争剧场队伍列表。**最小安全骨架 —— 契约未实证，实机验证后再定形。**

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:333 `static+0xa70 'Theater/teams'`；
      · probe.py urldisp 0xa70 只命中 DeploymentController::RequestStartMissionHandle /
        AddRefreshUI / AnalysisNightSpots / GameData::ReadUserInfo，**没有任何
        RequestTheater* 类读这个槽** ⇒ 发送方是 UI/XLua 委托，磁盘侧无 Request
        类可反汇编 ⇒ 信封与键均无实证。
    请求键：无实证。
    响应键：无实证。
    信封：判 plain 属最小安全选择（若客户端其实走 JSON 解析，会拿到 "[]" 这种
    合法空数组根，至少不抛解析异常）。
    落账：不动盘。
    """
    _ensure_plain_ack("Theater/teams")
    state.log_note("Theater/teams 请求（信封与键均未实证，回明文 []）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return []


@handler("Theater/vote")
def theater_vote(uid, req):
    """战争剧场事件投票。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:334 `static+0xa78 'Theater/vote'`；
      · 信封：probe.py requrl 95511 输出 RequestUrls+#0xa78，而 95511 =
        RequestTheaterInvestigation.Request（findmethod.py RequestTheater 列表）；
        静态表里没有独立的 investigation 路由，这解释了 17 条里为什么只有 vote。
        该类方法表为 Request/SuccessHandleData（meta 95511/95512）⇒ 明文 ack；
      · 请求键：keyscan 95511 --all → 'incident_id' / 'selection_id'。
    请求键：incident_id / selection_id。
    响应键：无。
    落账：幂等——theater_exercise_info.theater_vote 是 {incident_id: selection_id}
    字典，同一 incident 只记第一次（重复投票不覆盖、不报错）；缺 incident_id 时
    只回 [] 不落盘。键名 theater_vote 是本段新增的服务端私有键（客户端不读）。
    """
    _ensure_plain_ack("Theater/vote")
    incident = str(req.get("incident_id") or "").strip()
    selection = str(req.get("selection_id") or "").strip()
    if not incident:
        state.log_note("Theater/vote 缺 incident_id（幂等跳过）req=%r"
                       % (json.dumps(req, ensure_ascii=False)[:200],))
        return []

    def apply(d):
        blk = _theater_block(d)
        votes = blk.get("theater_vote")
        if not isinstance(votes, dict):
            votes = {}
            blk["theater_vote"] = votes
        if incident in votes:
            return "dup"
        votes[incident] = selection
        return "set"

    res = state.mutate(apply, "Theater/vote incident=%s selection=%s"
                       % (incident, selection))
    state.log_note("Theater/vote incident=%s selection=%s -> %s"
                   % (incident, selection, res))
    return []


@handler("Theater/startTheaterExercise")
def theater_start_exercise(uid, req):
    """战争剧场演习开始。**最小安全骨架 —— 契约未实证，实机验证后再定形。**

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:332 `static+0xa68
        'Theater/startTheaterExercise'`；
      · probe.py urldisp 0xa68 全部命中 DeploymentController::CheckBuild /
        TarkovEffect / GameData::ReadCatchData / ReadUserInfo / XLua 委托，
        无 RequestTheater* 类；findmethod.py 的 ExerciseStart /
        TheaterExerciseStart / RequestTheaterExercise 均 hits=0
        ⇒ 发送方在 UI 层，无 Request 类可定信封。
    请求键：无实证。
    响应键：无实证。
    信封：判 plain 属最小安全选择（同 Theater/teams 的理由）。
    落账：不动盘（没有演习会话的账本结构）。
    """
    _ensure_plain_ack("Theater/startTheaterExercise")
    state.log_note("Theater/startTheaterExercise 请求（未实证，回明文 []）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return []


@handler("Theater/balance")
def theater_balance(uid, req):
    """战争剧场余额刷新。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:339 `static+0xaa0 'Theater/balance'`；
      · 信封：类 RequestTheaterBalance（findmethod.py RequestTheater 列表，
        meta 95525 Request / 95526 SuccessJsonHandleData）⇒ 标准 JSON 信封；
      · 请求键：keyscan 95525 --all 无输出；
      · 响应键：keyscan 95526 无 get_Item（方法仅 0x120 字节）
        ⇒ 两侧键集均无实证。
    请求键：无。
    响应键：**无实证**。按同族 Explore/balance（handlers.py:4695）的口径，把
    theater_with_user_info 的**首行**平铺到顶层、并把原数组嵌套保留一份
    （Explore/balance 回 dict 可直平铺；这里是行数组，只能取首行 —— 「取首行」
    属推断，行数组里哪一行无证据，实机验证后再定形）。
    L1 侧 theater_with_user_info 当前是空数组 ⇒ 实机只回空对象 + 空嵌套。
    """
    d = state.load()
    rows = _theater_rows(d)
    out = dict(rows[0]) if rows else {}
    raw = d.get(THEATER_USER_KEY)
    out[THEATER_USER_KEY] = raw if isinstance(raw, (list, dict)) else []
    return out


@handler("Theater/bossBattle")
def theater_boss_battle(uid, req):
    """战争剧场 BOSS 战结算。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:342 `static+0xab8 'Theater/bossBattle'`；
      · 信封：probe.py requrl 95501 输出 RequestUrls+#0xab8 →
        RequestTheaterBossBattleFinish.Request；方法表 Request/SuccessJsonHandleData
        （meta 95501/95502）⇒ JSON 信封；
      · 响应键：keyscan 95502 → 'finish_para'（其余 '' / ',' 是字符串拆分噪声）；
      · 请求键：keyscan 95501 --all 只出 '...' ⇒ 留空。
    请求键：无实证。
    响应键：finish_para。
    落账：**不记账**——Theater 战斗的敌方/点位账本没有实证（同 Mission/battleFinish
    的账本在 Theater 侧不存在），造一套会在 endTheaterBattle 里对不上。
    finish_para 的形状（对象 / 字符串）keyscan 未给出，回空对象最中性；
    「契约未实证，实机验证后再定形」。
    """
    state.log_note("Theater/bossBattle 请求（finish_para 形状未实证，回空对象）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return {"finish_para": {}}


@handler("Theater/constructionCurPt")
def theater_construction_cur_pt(uid, req):
    """战争剧场建造当前点数（只读查询）。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:336 `static+0xa88
        'Theater/constructionCurPt'`；
      · 信封：probe.py requrl 95519 输出 RequestUrls+#0xa88 →
        RequestTheaterCurrentPT.Request；方法表 Request/SuccessJsonHandleData
        （meta 95519/95520）⇒ JSON 信封；
      · 响应键：keyscan 95520 → construction_group_id / lv / init_pt / pt；
      · 请求键：keyscan 95519 --all 只出 '...' ⇒ 留空。
    请求键：无实证。
    响应键：construction_group_id / lv / init_pt / pt。
    取值：从 L1 theater_exercise_info.theater_construction_info 的**首行**读
    （L1 现有形状就是数组，行内键与响应键同名）；无行时全部回 0 —— 不造进度。
    """
    blk = state.load().get(THEATER_INFO_KEY)
    rows = _theater_container(blk, "theater_construction_info", "list")
    row = rows[0] if rows and isinstance(rows[0], dict) else {}
    return {"construction_group_id": _theater_num(row, "construction_group_id", 0),
            "lv": _theater_num(row, "lv", 0),
            "init_pt": _theater_num(row, "init_pt", 0),
            "pt": _theater_num(row, "pt", 0)}


@handler("Theater/data")
def theater_data(uid, req):
    """战争剧场主数据（进图/刷新主界面）。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:337 `static+0xa90 'Theater/data'`；
      · 信封：probe.py requrl 95523 输出 RequestUrls+#0xa90 →
        RequestTheaterData.Request；方法表 Request/SuccessJsonHandleData
        （meta 95523/95524）⇒ JSON 信封；
      · 请求键：keyscan 95523 → 'theater_event_id'；
      · 响应键：keyscan 95524（76 条 get_Item，去重 23 个，其中
        construction_group_id/lv/init_pt/pt/incident_id 是嵌套行内键，见
        Theater/constructionCurPt 与 theater_construction_info）。
    请求键：theater_event_id。
    响应键：theater_info / theater_teams_info / theater_incident_info /
    theater_construction_info / theater_event_log / theater_area_type2_log /
    theater_id / theater_area_id / battle_pt / construction_pt / incident_pt /
    best_pt / user_pt / ap / is_open / last_withdraw_time /
    theater_cycle_withdraw_num。
    建档：l1 侧 theater_with_user_info = [] ⇒ 必须有服务端行才有内容可回。这里
    只做**最小建档**：把请求里的 theater_event_id 记进 theater_exercise_info
    （幂等，值来自请求、不派生），其余容器与标量一律取 L1 现有值或安全空值
    （空数组 / 空对象 / 0）。容器形态（list 还是 dict）与 is_open 的标量类型
    keyscan 未给出，按「空数组给日志类、空对象给 info 类、is_open 给布尔」
    下发，**契约未实证，实机验证后再定形**。
    """
    eid = str(req.get("theater_event_id") or "").strip()
    if eid:
        cur = state.load().get(THEATER_INFO_KEY)
        cur_eid = str((cur or {}).get("theater_event_id") or "") \
            if isinstance(cur, dict) else ""
        if cur_eid != eid:
            def apply(d):
                _theater_block(d)["theater_event_id"] = eid
                return eid
            state.mutate(apply, "Theater/data 建档 theater_event_id=%s" % eid)
    blk = state.load().get(THEATER_INFO_KEY)
    if not isinstance(blk, dict):
        blk = {}
    return {
        "theater_info": _theater_container(blk, "theater_info", "dict"),
        "theater_teams_info": _theater_container(blk, "theater_teams_info", "list"),
        "theater_incident_info": _theater_container(blk, "theater_incident_info",
                                                   "list"),
        "theater_construction_info": _theater_container(
            blk, "theater_construction_info", "list"),
        "theater_event_log": _theater_container(blk, "theater_event_log", "list"),
        "theater_area_type2_log": _theater_container(
            blk, "theater_area_type2_log", "list"),
        "theater_id": _theater_num(blk, "theater_id", 0),
        "theater_area_id": _theater_num(blk, "theater_area_id", 0),
        "battle_pt": _theater_num(blk, "battle_pt", 0),
        "construction_pt": _theater_num(blk, "construction_pt", 0),
        "incident_pt": _theater_num(blk, "incident_pt", 0),
        "best_pt": _theater_num(blk, "best_pt", 0),
        "user_pt": _theater_num(blk, "user_pt", 0),
        "ap": _theater_num(blk, "ap", 0),
        "is_open": bool(_theater_num(blk, "is_open", 0)),
        "last_withdraw_time": _theater_num(blk, "last_withdraw_time", 0),
        "theater_cycle_withdraw_num": _theater_num(
            blk, "theater_cycle_withdraw_num", 0),
    }


@handler("Theater/endTheaterBattle")
def theater_end_battle(uid, req):
    """战争剧场战斗结算。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:331 `static+0xa60
        'Theater/endTheaterBattle'`；
      · 信封：对应类 RequestTheaterBattleFinish（findmethod.py RequestTheater
        列表，meta 95498 Request / 95499 SuccessJsonHandleData）⇒ JSON 信封；
      · 响应键：keyscan 95499 → status / score / fight_success_condition /
        finish_para / next_enemy_no；
      · 请求键：keyscan 95498 --all 无输出（方法 0x134c 但无可解析字面量槽）
        ⇒ 留空。
    请求键：无实证。
    响应键：status / score / fight_success_condition / finish_para / next_enemy_no。
    落账：**不记账**（Theater 的敌方/点位/得分账本无实证，理由同 Theater/bossBattle）。
    取值：status=0 / score=0 / fight_success_condition=0 / next_enemy_no=0、
    finish_para={} 是「结构合法」的空值，**不是**对局结果 —— 客户端若按
    status 判胜负会走失败分支，这是最小安全骨架的已知代价，实机验证后按
    crashlog 再定形。
    """
    state.log_note("Theater/endTheaterBattle 请求（无记账口径，回 0 值骨架）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return {"status": 0,
            "score": 0,
            "fight_success_condition": 0,
            "finish_para": {},
            "next_enemy_no": 0}


@handler("Theater/finishExercise")
def theater_finish_exercise(uid, req):
    """战争剧场演习结算。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:343 `static+0xac0
        'Theater/finishExercise'`；
      · 信封：probe.py requrl 95508 输出 RequestUrls+#0xac0 →
        RequestTheaterExerciseFinish.Request；方法表 Request/SuccessHandleData
        （meta 95508/95509）⇒ 明文 ack；
      · 请求键：keyscan 95508 --all 只出 '...' ⇒ 留空。
    请求键：无实证。
    响应键：无。
    落账：**不发奖、不消费场次**——与 Mission/endTrialExercise 不同，Theater
    演习的付费会话 / 奖励阶梯 / 场次计数在 L1 与静态表里都无实证，凭空造一套
    会话只会把奖励发错；只留痕，等实机抓到请求体与奖励表再定形。
    """
    _ensure_plain_ack("Theater/finishExercise")
    state.log_note("Theater/finishExercise 请求（无奖励口径，回明文 []）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return []


@handler("Theater/abortExercise")
def theater_abort_exercise(uid, req):
    """战争剧场演习中止。**最小安全骨架 —— 契约未实证，实机验证后再定形。**

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:340 `static+0xaa8
        'Theater/abortExercise'`；
      · probe.py urldisp 0xaa8 只命中 DeploymentController::RequestStartMission /
        BattleController::RequestSangvisSimulatorBattleFinish 等，无 RequestTheater*
        类；findmethod.py 无 AbortExercise 类 ⇒ 发送方在 UI 层，信封与键均无实证。
    请求键：无实证。
    响应键：无实证。
    信封：判 plain 属最小安全选择（同 Theater/teams 的理由）。
    落账：不动盘（没有演习会话可中止）。
    """
    _ensure_plain_ack("Theater/abortExercise")
    state.log_note("Theater/abortExercise 请求（未实证，回明文 []）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return []


@handler("Theater/withdrawExercise")
def theater_withdraw_exercise(uid, req):
    """战争剧场演习撤退。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:341 `static+0xab0
        'Theater/withdrawExercise'`；
      · 信封：probe.py requrl 95513 输出 RequestUrls+#0xab0 →
        RequestTheaterBattleWithdraw.Request；方法表 Request/SuccessHandleData
        （meta 95513/95514）⇒ 明文 ack；
      · 请求键：keyscan 95513 --all 只出 '...' ⇒ 留空。
    请求键：无实证。
    响应键：无。
    落账：只把 last_withdraw_time 记成当前时间（Theater/data 的响应键里有这个
    键，语义与 Mission/abortTrial 的 last_battle_finish_time 同族：撤回/中止
    时打时间戳）。不动其它字段——撤回是否退还次数无实证。
    """
    _ensure_plain_ack("Theater/withdrawExercise")
    now = state.now()

    def apply(d):
        _theater_block(d)["last_withdraw_time"] = now
        return now

    state.mutate(apply, "Theater/withdrawExercise last_withdraw_time=%s" % now)
    return []


@handler("Theater/makeConstruction")
def theater_make_construction(uid, req):
    """战争剧场建造。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:335 `static+0xa80
        'Theater/makeConstruction'`；
      · 信封：probe.py requrl 95517 输出 RequestUrls+#0xa80 →
        RequestTheaterMakeConstruction.Request；方法表 Request/SuccessHandleData
        （meta 95517/95518）⇒ 明文 ack；
      · 请求键：keyscan 95517 --all → 'group_id' / 'num'。
    请求键：group_id / num。
    响应键：无。
    落账：**不扣材料、不推进 lv**——建造消耗的道具 id / 点数口径没有任何实证
    （data/stc/ 无 theater 表，theater_construction_info 为空），凭空扣料会直接
    吃掉玩家资源。只留痕，等实机抓到扣料前后的 L1 差分再补。
    """
    _ensure_plain_ack("Theater/makeConstruction")
    group = str(req.get("group_id") or "").strip()
    num = _req_int(req, "num", 0)
    state.log_note("Theater/makeConstruction group_id=%s num=%d"
                   "（扣料口径未实证，不落账）" % (group, num))
    return []


@handler("Theater/teamAgainstBossEffect")
def theater_team_against_boss_effect(uid, req):
    """战争剧场队伍对 BOSS 的加成效果（只读）。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:344 `static+0xac8
        'Theater/teamAgainstBossEffect'`；
      · 信封：probe.py requrl 95529 输出 RequestUrls+#0xac8 →
        RequestTheaterTeamEffect.Request；方法表 Request/SuccessJsonHandleData
        （meta 95529/95530）⇒ JSON 信封；
      · 请求键：keyscan 95529 --all → 'theater_area_id' / 'theater_teams'；
      · 响应键：keyscan 95530 无 get_Item（方法仅 0x80 字节）⇒ 留空数组。
    请求键：theater_area_id / theater_teams。
    响应键：无实证。
    取值：回空对象（键集为空、方法只 0x80 字节，客户端大概率不取键）。
    「契约未实证，实机验证后再定形」。
    """
    state.log_note("Theater/teamAgainstBossEffect 请求（响应键未实证，回空对象）req=%r"
                   % (json.dumps(req, ensure_ascii=False)[:200],))
    return {}


@handler("Theater/prizeData")
def theater_prize_data(uid, req):
    """战争剧场奖励状态查询。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:345 `static+0xad0 'Theater/prizeData'`；
      · 信封：probe.py requrl 95531 输出 RequestUrls+#0xad0 →
        RequestTheaterRewardState.Request；方法表 Request/SuccessJsonHandleData
        （meta 95531/95532）⇒ JSON 信封；
      · 响应键：keyscan 95532 → 'type' / 'occupied_ids'（'102' 为数组元素类型名
        噪声）；
      · 请求键：keyscan 95531 --all 只出 '...' ⇒ 留空。
    请求键：无实证。
    响应键：type / occupied_ids。
    取值：type=0、occupied_ids=[] —— 没有任何已领/已占的奖励记录（L1 无
    theater 奖励账本），回 0 + 空数组即「一条都没领」，不造条目。
    """
    return {"type": 0, "occupied_ids": []}


@handler("Theater/occupiedPrize")
def theater_occupied_prize(uid, req):
    """战争剧场领取奖励。**信封 = JSON（'#'+gzip）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:346 `static+0xad8
        'Theater/occupiedPrize'`；
      · 信封：probe.py requrl 95535 输出 RequestUrls+#0xad8 →
        RequestTheaterSendReward.Request；方法表 Request/SuccessJsonHandleData
        （meta 95535/95536）⇒ JSON 信封；
      · 请求键：keyscan 95535 --all → 'type' / 'occupied_id'；
      · 响应键：keyscan 95536 → 'theaterReward'（'2' 为元素类型名噪声）。
    请求键：type / occupied_id。
    响应键：theaterReward（一个 Package 对象）。
    取值：theaterReward = 空 Package（_package()，handlers.py:4830 的标准键集）。
    **不发奖、不落账**——Theater 的奖励表（哪个 occupied_id 对应哪个 prize_id）
    在 data/stc/ 里完全不存在，凭空发奖会直接污染玩家账本。空 Package 是
    Package::GetPackage 能安全消费的合法形状（同 Index/getEventPrize 的拒绝分支，
    handlers.py:14470）。
    """
    kind = str(req.get("type") or "").strip()
    oid = str(req.get("occupied_id") or "").strip()
    state.log_note("Theater/occupiedPrize type=%s occupied_id=%s"
                   "（奖励表未实证，回空 Package）" % (kind, oid))
    return {"theaterReward": _package()}


@handler("Explore/balance")
def explore_balance(uid, req):
    """探索/后勤结算（钱包刷新）。

    ExploreData.DecodeExploreBalance 吃的是**explore_info 本身**（登录路径
    GameData::ReadUserInfo 传的就是那一层），所以这里把 explore_info 的键平铺到
    顶层直出；同时保留 explore_info 嵌套一份兼容旧口径。只回嵌套时客户端
    get_Count 会抛 "The JsonData instance has to be initialized first"
    （2026-10-08 logcat 实证，导致领奖后顶栏钱包不刷新、要重登才对齐）。
    """
    ex = l1().get("explore_info", {}) or {}
    out = dict(ex)
    out["explore_info"] = ex
    return out
