"""handlers.py 宿舍+社交域原文搬运（源：server/handlers.py 354-1910 宿舍线/救助站/备用宿舍/黑卡商城、28314-29415 好友系统、29416-29639 每日状态、29719-30174 好友列表类端点、38366-38954 Dorm 族 11 条补齐；正文逐行未改，仅文件头新增）。"""
import json
import os
import random
import sys
import threading

import state
from .common import _rb_tick
import procurement_themes as procurement

from .common import (BASE, _arg_int, _bj_day_start, _game_config_int,
                     _game_config_str, _item_num, _lock, _quest_tick,
                     handler, l1, stc, _fi_int)

# ---------------------------------------------------------------- 宿舍线
#
# 客户端数据流（M18 定案；键名用 tools/keyscan.py 从 IL2CPP 反汇编逐键读出，
# 被反作弊弄坏的 2048 条字面量用 tools/fix_literals.py 从运行时内存修补）：
#
#   Friend/dormInfo ← 宿舍主数据。**furniture_data=true 时必须带
#       furniture_with_user_info**：DormController.RequestDormListHandle 读这个键，
#       DormData.ReadUserFurniture 逐行建 Furniture。缺了它，客户端本地
#       GameData.listFurniture 为 null → 收纳库/编辑一开就
#       Data.GetIdleFurnitureCount() NRE（M18 crashlog 实证）。
#   家具行 = {"id","dorm","x","y","furniture_id"} —— 5 个键全部来自
#       Furniture::.ctor(JsonData,bool)（0x311e4f4）的 get_Item 调用。
#   Dorm/get_build_coin ← 电池收集；响应键 build_coin / remain_coin
#       （RequestGetBuildCoin.SuccessJsonHandleData 0x2e8d8c8）。
#   Dorm/gasha ← 采购数据；响应键 activity_list（池）/ reward_list（奖品）/
#       gasha_exchange_list（兑换清单）/ gasha_id / exchange_tickets
#       （GashaponController.RequestGashaDataHandle 0x349695c）。
#         池行   Gasha::.ctor        = id/name/type/start_time/end_time/banner/
#                                      preview/price_1/price_10/sort
#         奖品行 GashaPrize::.ctor   = id/item_id/item_type/pool/exchange_cost/
#                                      is_exchange/blackcard_exchange_cost/
#                                      is_blackcard_exchange
#       item_type: 1=家具 2=装扮 3=礼物（EPrizeItemType 枚举默认值实证）。
#
# 静态表 furniture(5071) / furniture_classes(5172) 客户端自己从 stc 包读；
# 服务端这两张表只用来造玩家家具与奖池（tools/gen_dorm_tables.py 生成）。

# game_config_info.dorm_furniture_position_init（1 号宿舍初始家具就位表）+
# spare_dorm_decoration（204/207 = 当前铺设的地板/墙纸，位置 0|0）
FURNITURE_BASIC_INIT = ((201, 18, 4), (202, 3, 6), (203, 10, 6), (204, 0, 0),
                        (205, 10, 0), (206, 6, 6), (207, 0, 0))
DORM_ROOMS = 10                  # user_info.maxdorm
# 最后访问的宿舍房间（电池红点只按它判断，见 Index/home.build_coin_flag）
DORM_CUR_ROOM_KEY = "dorm_build_coin_current_room"
DORM_SCORE_INIT = 3200           # game_config_info.dorm_score_init
BUILD_COIN_MAX = 9999            # game_config_info.build_coin_max
# game_config_info.dorm_build_coin_range_time = "10,11,12,13|18,...,24"
# （24 = 当天 24:00，即可收取窗口 10:00-13:59 / 18:00-23:59）。
# 已确认口径（计划批次3-12）：**可收取窗口内不产出**，窗口外累积。
BC_PERIODS = ((10, 14), (18, 24))
# 产出窗口 = BC_PERIODS 的补集（北京时间，逐日切；[00:00,10:00)、[14:00,18:00)）
BC_PRODUCE_PERIODS = ((0, 10), (14, 18))
BC_RATE_MIN = 80                 # 每小时电池产量下限（舒适度低也保底）
BC_CONTAINER_FALLBACK = 1000     # dorm_material_coefficients 读空时的容器上限（客户端同口径）
ITEM_FURNITURE_COIN = 41         # 采购币
ITEM_EXCHANGE_COIN = 42          # 兑换券
GASHA_PRICE_1 = 10               # 单抽价（采购币）
GASHA_PRICE_10 = 100             # 十连价
GASHA_EXCHANGE_COST = 10         # 兑换券换家具单价
SKIN_EXCHANGE_COST = 100         # 兑换券换皮肤单价（池子里的装扮只能这么拿）
# 抽奖皮肤权重（2026-12-16 独立复核修正）：
#   · 客户端可完整展示名单（gasha_skin_ok.json）内的年份自身皮肤：0.02；
#   · 名单外的年份自身皮肤（2023-2025 的 PC 重打包批客户端 spine 包缺失，
#     GashaSkinDisplayController.UpdateSkin 有 NRE 风险）：0.005（按可展示
#     名单降权到 1/4，仍 >0；保留「该池年份自身皮肤可抽」路径，未实机前
#     不排除）。
#   · 家具权重保持原口径 max(1, 6 - _furniture_rank(item_id))（1..3）。
# 在这个量级下各池单抽出皮率最高 ≈0.85%（2021），旧池（2016-2022）不再
# 是固定 skin=1 时的 1/6~2/5；2023≈0.27%、2024≈0.25%、2025≈0.002%
# （最新池 596 件家具里 5 只名单外皮肤，只作极低概率保底）。
# 兑换券口径：皮肤 100 券 ≈ 100 单抽 ≈ 1000 采购币，出皮率 ≤1%/抽 时
# 直接抽不会比攒券兑换更划算。
GASHA_SKIN_WEIGHT_OK = 0.02
GASHA_SKIN_WEIGHT_RISK = 0.005
# 最新限时池补入低星家具的口径。数据事实（furniture_classes.json，confirmed）：
#   2021-2025 的套装全部 rank5（2023=65 件/2024=14 件/2025=56 件，全 rank5）；
#   rank3/4 只存在于 2016-2020：2016 90+73、2017 17+172、2018 96、2019 18、
#   2020 13，共 479 件。官方没有独立「3/4★池」——池 = 该年套装全部家具，
#   稀有度是单件属性（skillmap §2.2）；当前本地移植按「年份 ∪ 低星」并集补充。
# GF_GASHA_LOWSTAR=1（默认）保留并集；设 0 回官方年份池，仅用于对照。
GASHA_EXTRA_YEARS = (2023, 2024)
GASHA_EXTRA_RANKS = (3, 4)
GASHA_LOWSTAR_ENABLED = os.environ.get("GF_GASHA_LOWSTAR", "1") == "1"
_GASHA_LOWSTAR_LOGGED = False
# 采购横幅：客户端把池行的 banner 字段拼成 `activity/<name>` 去 CDN 取图
# （实机日志实证：GET http://gf-cn.cdn.sunborngame.com/activity/GashaBanner_2016.png），
# 我们按 basename 从 data/cdn/ 发（gfserver.py 的 /activity/ 路由，往目录丢件即生效）。
# GASHA_BANNER 是自制占位图（826×606，形状不对、缺中文字库，只做兜底）；
# 真横幅按年份挂（1873×596）：官方原件的两个来源都在本地/CDN 拿得到——
#   · PC 继承版客户端缓存 %LocalLow%\上海散爆网络科技有限公司\少女前线\activity\
#   · 官方 CDN https://gf-cn.cdn.sunborngame.com/activity/（2026-10 仍在线）
GASHA_BANNER = "GashaBanner_2016.png"
GASHA_BANNERS = {
    2016: "banner_Halloween2016_re1.jpg",
    2017: "banner_Halloween2017_re1.jpg",
    2018: "banner_Halloween2018_re1.jpg",
    2019: "banner_Halloween2019_re1.jpg",
    2020: "banner_Halloween2020_re1.jpg",
    2021: "banner_Halloween2021_re.jpg",
    2022: "banner_HalloweenV2022_re.jpg",
    2023: "banner_HalloweenV2023_re.jpg",
    2024: "banner_WitchV2024_re.jpg",
    2025: "banner_LetterV2025_re.jpg",
}

# ---- 黑卡商城（GashaponController 的「黑卡兑换」页）------------------------
# 客户端 GashaPrize.BindToGashaBlack 把 pool 串按 ',' 拆开后逐个 Int32.Parse，
# 只要有一段 == game_config_info.gasha_commonPool（=1）就把这条奖品算作
# 「黑卡可换」。所以黑卡在售品 = pool 串里含 "1" 的行（我们只放 "1"，
# 这样它们不会混进任何年份的采购池）。
# 兑换价 blackcard_exchange_cost 的单位是**黑卡张数**；客户端本地按
# UserInfo.blackCardPieces（= 道具 54 PieceBlackCard 的个数）除以
# game_config_info.BlackCardpiece_Num（=10）算能换几张。
BLACKCARD_POOL = "1"             # game_config_info.gasha_commonPool
ITEM_BLACKCARD_PIECE = 54        # PieceBlackCard（黑卡碎片，10 片 = 1 张）
ITEM_SKIN_EXCHANGE = 43          # Skin_Exchange（黑卡本体，合成产物）
BLACKCARD_PIECE_PER_CARD = 10    # game_config_info.BlackCardpiece_Num
BLACKCARD_STOCK_YEARS = (2016,)  # 黑卡商城的在售旧套装（其余年份走采购池）
# 另外把**最新一年**（= 采购池那套）也挂上：老套装开档就全送给玩家了，
# 界面上全是「已获取」点不动，只有最新套装有真能换的东西。
BLACKCARD_STOCK_MIN = 300        # 开档一次性发的黑卡碎片（30 张卡）
BLACKCARD_SKIN_COST = 3          # 换装货架单价（张）

_derived = {}                    # tag -> (id(源表对象), 派生对象)


def _furniture_rows():
    """静态家具表（5071，3107 行；列名见 tools/gen_dorm_tables.py）。"""
    return stc("furniture")


def _furniture_by_id():
    rows = _furniture_rows()
    with _lock:
        rec = _derived.get("furidx")
        if rec and rec[0] == id(rows):
            return rec[1]
    idx = {int(r["id"]): r for r in rows}
    with _lock:
        _derived["furidx"] = (id(rows), idx)
    return idx


def _furniture_rank(fid):
    """家具稀有度 = 它所属套装的 rank（furniture_classes.rank，2..5）。"""
    f = _furniture_by_id().get(int(fid))
    if not f:
        return 3
    for c in stc("furniture_classes"):
        if int(c["id"]) == int(f["classes"]):
            return int(c.get("rank") or 3)
    return 3


def _furniture_class(cid):
    """家具套装行（furniture_classes）。"""
    for c in stc("furniture_classes"):
        if int(c["id"]) == int(cid):
            return c
    return None


def _dorm_score_rows(rows, room):
    """该宿舍舒适度 = dorm_score_init + 已摆放家具 deco_rate 之和。"""
    score = DORM_SCORE_INIT
    fur = _furniture_by_id()
    for r in rows:
        if str(r.get("dorm")) != str(room):
            continue
        f = fur.get(int(r.get("furniture_id") or 0))
        if f:
            score += int(f.get("deco_rate") or 0)
    return score


def _dorm_room_count(d):
    """普通宿舍间数 = int(user_info.maxdorm)（可随 gemToMax 买到 14）。

    读不到/非法回 DORM_ROOMS（10）兜底；至少 1 间。
    """
    try:
        n = int((state.ui(d)).get("maxdorm") or 0)
    except (TypeError, ValueError):
        n = 0
    return max(1, n) if n else DORM_ROOMS


def _refresh_dorm_meta(d):
    """按家具清单重算 dorm_score_info / furniture_collect_info（登录包里两块）。"""
    rows = d.get("furniture_with_user_info") or []
    uid = str(state.ui(d).get("id"))
    d["dorm_score_info"] = {
        str(r): {"user_id": uid, "dorm_id": str(r),
                 "score": str(_dorm_score_rows(rows, r))}
        for r in range(1, _dorm_room_count(d) + 1)}
    owned, seen = [], set()
    for r in rows:
        fid = str(r.get("furniture_id"))
        if fid not in seen:
            seen.add(fid)
            owned.append({"furniture_id": fid})
    d["furniture_collect_info"] = owned


def _ensure_furniture(d):
    """一次性造玩家家具：**最新一年的套装留作采购池**，其余图鉴内套装全给，
    外加 1 号宿舍初始家具就位。

    留一手是为了采购有东西可抽（全给的话十连只会出一堆兑换券）；
    未摆放 = dorm 0 / x,y = -1（收纳库口径：客户端按位置判"闲置"）。
    顺手把采购币/兑换券补足，否则采购页有池子也抽不动。
    """
    if d.get("furniture_with_user_info"):
        return False
    classes = {int(c["id"]): c for c in stc("furniture_classes")}
    newest = max([int(c.get("years") or 0) for c in stc("furniture_classes")] or [0])
    rows, seen, nid = [], set(), 1
    placed = {fid: (x, y) for fid, x, y in FURNITURE_BASIC_INIT}
    for f in _furniture_rows():
        fid = int(f["id"])
        c = classes.get(int(f["classes"]))
        if not c or int(c.get("is_showed") or 0) != 1 or fid in seen:
            continue
        if int(c.get("years") or 0) == newest and fid not in placed:
            continue                      # 最新套装留给采购
        seen.add(fid)
        pos = placed.get(fid)
        rows.append({"id": str(nid), "dorm": "1" if pos else "0",
                     "x": pos[0] if pos else -1, "y": pos[1] if pos else -1,
                     "furniture_id": str(fid)})
        nid += 1
    for fid, x, y in FURNITURE_BASIC_INIT:      # 基础家具不在图鉴里也补
        if fid not in seen:
            seen.add(fid)
            rows.append({"id": str(nid), "dorm": "1", "x": x, "y": y,
                         "furniture_id": str(fid)})
            nid += 1
    d["furniture_with_user_info"] = rows
    # 电池容器计时起点：从建号这一刻开始累积（否则 ts=0 永远算不出产量）
    bc = d.setdefault("dorm_build_coin", {})
    for room in range(1, DORM_ROOMS + 1):
        bc.setdefault(str(room), {"accrued": 0, "ts": state.now()})
    if _item_num(d, ITEM_FURNITURE_COIN) < 2000:
        state.add_item(d, ITEM_FURNITURE_COIN,
                       20000 - _item_num(d, ITEM_FURNITURE_COIN))
    if _item_num(d, ITEM_EXCHANGE_COIN) < 100:
        state.add_item(d, ITEM_EXCHANGE_COIN,
                       200 - _item_num(d, ITEM_EXCHANGE_COIN))
    _refresh_dorm_meta(d)
    return True


def _bc_missing(d, now):
    bc = d.get("dorm_build_coin")
    if not isinstance(bc, dict):
        bc = {}
    for i in range(1, _dorm_room_count(d) + 1):
        key = str(i)
        row = bc.get(key)
        if not isinstance(row, dict) or not 0 < _arg_int(row.get("ts"), 0) <= now:
            yield key


def _bc_needs_init(d):
    return any(_bc_missing(d, state.now()))


def _ensure_bc(d):
    now = state.now()
    missing = list(_bc_missing(d, now))
    if not isinstance(d.get("dorm_build_coin"), dict):
        d["dorm_build_coin"] = {}
    bc = d["dorm_build_coin"]
    for key in missing:
        row = bc.get(key)
        if not isinstance(row, dict):
            row = bc[key] = {"accrued": 0}
        row["ts"] = now
    return bool(missing)


def _bc_hours(t0, t1):
    """[t0,t1) 内电池**实际产出**的小时数（北京时间口径，同游戏日切）。

    已确认口径：可收取窗口 10:00-13:59 / 18:00-23:59 内**不产出**，
    其余时间（[00:00,10:00)、[14:00,18:00)）累积。此函数只数产出窗口，
    与 BC_PERIODS 的补集 BC_PRODUCE_PERIODS 对应。
    """
    if t1 <= t0:
        return 0.0
    if t1 - t0 > 60 * 86400:                    # 太久没上：按 60 天封顶
        t0 = t1 - 60 * 86400
    total = 0.0
    day = _bj_day_start(t0)
    while day < t1:
        for h0, h1 in BC_PRODUCE_PERIODS:
            lo = max(day + h0 * 3600, t0)
            hi = min(day + h1 * 3600, t1)
            if hi > lo:
                total += (hi - lo) / 3600.0
        day += 86400
    return total


def _bc_rate(rows, d=None, room=None):
    """每小时电池产量：按**全宿舍舒适度合计**（计划批次3-12），保底 BC_RATE_MIN。

    room 参数保留兼容旧调用；单房间舒适度不再参与产量公式。
    间数随 user_info.maxdorm（d 缺省时读当前 L1）。
    """
    count = _dorm_room_count(d) if d is not None else _dorm_room_count(l1())
    total = sum(_dorm_score_rows(rows, r) for r in range(1, count + 1))
    return max(BC_RATE_MIN, total // 20)


def _bc_amount(d, room):
    """只读：容器里当前可收集的电池数（不写盘——dormInfo 调用极频繁）。

    容器上限 = _bc_container_max(d)（= 80 × maxdorm），**不是** BUILD_COIN_MAX：
    后者（game_config build_coin_max=9999）是**总持有上限**，客户端只在收取时
    用它钳 `buildCoin+build_coin`（VA 0x2e8d9cc），与容器容量无关。
    """
    st = (d.get("dorm_build_coin") or {}).get(str(room)) or {}
    acc = int(st.get("accrued") or 0)
    ts = int(st.get("ts") or 0)
    if not ts:
        return acc
    hours = _bc_hours(ts, state.now())
    if hours <= 0:
        return acc
    return min(_bc_container_max(d),
               acc + int(hours * _bc_rate(
                   d.get("furniture_with_user_info") or [], d, room)))


def _bc_collectible(d, room):
    """电池红点/可收取口径：容器余量再钳掉**道具 506 持有上限的剩余空间**。

    build_coin_max(9999) 是总持有上限（客户端收取时
    `buildCoin = Min(buildCoin+build_coin, 9999)`，VA 0x2e8d9cc）。道具 506
    已持有 9999 满仓时，容器里再有电池也**收不走**——旧红点只看
    `_bc_amount>0`，满仓时永远亮着假红点（2026-10-24 本片区实证）。
    collectible = max(0, min(容器余量, 9999 - 持有数))。
    红点和实际领取按可领数，容器显示独立的已充数量。


    """
    have = _item_num(d, 506)
    return max(0, min(_bc_amount(d, room), BUILD_COIN_MAX - have))


def _dorm_current_room(d):
    """L1 记录的最后访问宿舍房间（缺键回 "1"）。

    存量迁移策略（2026-10-23 定案，不要求客户端改）：
      · 旧存档里这个键**要么缺失、要么恒为 "1"**——修复前每条无参
        `Friend/dormInfo`（实抓 body 只有 `{"furniture_data":false}`）都会
        把它写回 1，真实房间号从未留下过，无法从历史反推；
      · 因此不做一次性重写/猜测：缺键与非数字都按 "1"（1 号房）处理，
        存量 "1" 原样保留；
      · 之后由**显式带 dorm_id 的请求**校正：`Dorm/get_build_coin`
        （实抓 `{"v_user_id":"9900001","dorm_id":1}`）与带 dorm_id 的
        `Friend/dormInfo` 都会写这个键。玩家在 N 号房收一次电池，
        红点口径即切到 N 号房；
      · 在客户端上报之前，红点只反映 1 号房余量。这是最保守的默认值，
        不会把未知房间误判成「有电池」。
    """
    v = str(d.get(DORM_CUR_ROOM_KEY) or "1")
    return v if v.isdigit() else "1"


def _req_dorm_room(req):
    """请求里显式带的 dorm_id；缺失/空/非数字回 None。

    无参 dormInfo（`{"furniture_data":false}`）只是回宿舍信息，不能把
    「最后访问房间」覆盖回 1，否则刚进 2 号房再离开，home 红点又按 1 号房算。
    `dormId` 是兼容别名（Dorm/change 实抓用的是 `dorm_id`）。
    """
    req = req or {}
    v = req.get("dorm_id")
    if v in (None, ""):
        v = req.get("dormId")
    if v in (None, ""):
        return None
    v = str(v)
    return v if v.isdigit() and int(v) > 0 else None


def _bc_container_max(d):
    """电池**容器**上限 = game_config `dorm_material_coefficients` 第 1 项（80）
    × `user_info.maxdorm`；配置读空时兜底 1000（客户端同口径）。

    客户端 DormBatteryContainerController::get_maxBuildCoin（VA 0x3521660，磁盘
    密文，从 tools/_seg_6.bin 反汇编）= Data::GetString('dorm_material_coefficients')
    → Split(',')[0] = '80' → mul UserInfo.maxDorm（字段偏移 +0xb0）；同一公式在
    NavigationItemStationController::InitDorm（VA 0x3884734）复用。
    本档 dorm_material_coefficients="80,10,0.1,…"、maxdorm=10 → **800**。
    """
    try:
        parts = _game_config_str("dorm_material_coefficients").split(",")
        per = int(parts[0].strip()) if parts and parts[0].strip() else 0
    except (ValueError, IndexError):
        per = 0
    if per <= 0:
        return BC_CONTAINER_FALLBACK
    try:
        rooms = int((state.ui(d)).get("maxdorm") or 0)
    except (TypeError, ValueError):
        rooms = 0
    if rooms <= 0:
        rooms = DORM_ROOMS
    return per * rooms


def _bc_period_now(now=None):
    """当前落在哪个电池时段内 → (start, end) 时间戳；不在任何时段内 → None。

    时段 = game_config `dorm_build_coin_range_time`（"10,11,12,13|18,…,24"）：
    客户端 Data::GetDailyBuildCoinTimePeriod(VA 0x21be418) 解析成 [start,end) 对、
    Data::CurrentGetBuildCoinPeriodId(VA 0x21be098) 判 now ∈ [start,end)。
    可收取窗口 = 10:00-13:59 / 18:00-23:59（BC_PERIODS 的 24 = 当天 24:00）。
    """
    now = int(state.now() if now is None else now)
    day = _bj_day_start(now)
    # 兼容潜在的跨零点窗口：前一天与当天都查（当前 BC_PERIODS 不跨零点）
    for d0 in (day - 86400, day):
        for h0, h1 in BC_PERIODS:
            start = d0 + h0 * 3600
            end = start + (h1 - h0) * 3600
            if start <= now < end:
                return start, end
    return None


def _bc_can_get(d, room, now=None):
    """客户端 Data::CanGetBuildCoinNow(true)（VA 0x21bdf5c）的镜像：
    **当前在时段内 且 本时段还没收过**（收取会把容器 ts 推到现在，见
    dorm_get_build_coin）。保留供时段相关逻辑使用；dormInfo / Index/home 的
    build_coin_flag 自 2026-10-19 起改为「容器余量 > 0」，不再用本函数。

    旧实现用「容器非空（acc>0）」当可收标志 —— 方向（>0）对，但语义错：
    容器里有存量并不等于「现在能收」。
    """
    now = int(state.now() if now is None else now)
    per = _bc_period_now(now)
    if per is None:
        return False
    st = (d.get("dorm_build_coin") or {}).get(str(room)) or {}
    try:
        ts = int(st.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    return not (per[0] <= ts < per[1])


# ---------------------------------------------------------- 救助站（可领养动物）
# 救助站 = 宿舍 1 号房的 102~105 号设施（RescueRoomMain_101 / RescueRoomPetHouse_102..105）。
# 可领养动物的**唯一数据源**是 establish 行的 build_tmp_data：官方 Index/index 样本
# （83 键）里只有这 4 行的 build_tmp_data 非空，值是
#   "<furniture_id>,<build_coin>,<gem>,<establish_type>,<pet_name>"
# 例："40105,600,600,102,2105"；同一份数据在 Friend/dormInfo 的
# establish_build_result 里拆成数组 ["40105","600","600","102","2105"]。
# 本服这 4 行的 build_tmp_data 原本全是 null → Establish.pet 恒 null →
# DormEstablishDetailController.OnClickAdopt 读 establish+0x38 直接 NRE
# （crashlog:9790-9800），且 NavigationItemStationController.InitRescueStation /
# MotherBaseController.Initjiuzhuzhan 按 [e+0x38]!=null && pet+0x28!=null 点亮
# 红点/图标，所以既无列表也无红点。
#
# 官方样本当天挑中的家具（= build_tmp_data 第 1 段）：102→40105、103→40202、
# 104→40404、105→40503。挑哪一件是服务端每日随机，样本只留下那一天的值；这里
# 照样本复现，让本地移植状态与官方样本逐字可比。
RESCUE_PET_FURNITURE = {"102": "40105", "103": "40202",
                        "104": "40404", "105": "40503"}


def _rescue_build_tmp(row):
    """按该房自己的 parameter_1 / parameter_2 算出 build_tmp_data。

    规则（已用官方样本 + 家具表闭合验证，无需猜）：
      parameter_1 与 parameter_2 是**同下标平行表**（下标 0 都是占位 "0"），
      `parameter_2[i]` 恒等于 `furniture(parameter_1[i][0]).bonus_id`
      —— 本服 102~105 四房共 36 对，0 处不符（对照 data/stc/furniture.json）。
      parameter_1[i] = "<furniture_id>,<权重>,<build_coin>,<gem>"（第 2 段权重
      只用于服务端挑选用，不下发）。
    于是 build_tmp_data = "<furniture_id>,<build_coin>,<gem>,<establish_type>,
    <pet_name>"，与官方样本逐字一致（102 房 → "40105,600,600,102,2105"）。
    客户端 PetInfo..ctor 按 furniture_id 查家具表拿 furnitureInfo（查不到会报
    "设施产出家具id错误："、bonus_id=0 会报 "设施产出的家具bonus_id为0："），
    所以 pet_name 必须等于该家具的 bonus_id —— 上面的恒等关系保证了这一点。
    """
    et = str(row.get("establish_type") or "")
    want = RESCUE_PET_FURNITURE.get(et)
    p1 = [c.split(",") for c in str(row.get("parameter_1") or "").split("|") if c]
    p2 = str(row.get("parameter_2") or "").split(",")
    cand = [(a, p2[i]) for i, a in enumerate(p1)
            if len(a) >= 4 and i < len(p2) and a[0] not in ("", "0")]
    if not cand:
        return ""
    pick = cand[0]                        # 表变了 → 退回第一件（确定性）
    for a, pet in cand:
        if a[0] == want:
            pick = (a, pet)
            break
    a, pet = pick
    return ",".join([a[0], a[2], a[3], et, pet])


def settle_rescue_pets(d):
    """救助站补可领养动物（幂等）：把 102~105 房的 build_tmp_data 填上。

    只补空值 —— 已有值（含客户端/其它流程写过的）一律不动，也不动
    build_starttime / build_num：官方样本那两列是 1790299407 / "1"，但反汇编
    证据里没有任何一处把它们接到 pet 上（点亮列表的判据是
    [establish+0x38]!=null && pet+0x28!=null），所以保持最小改动。
    那两列归制造对账管（settle_develop_reconcile / _outhouse_want：102 按
    装备+妖精 act 条数对齐），与救助站互不干扰。
    返回本次补了几行。
    """
    n = 0
    for row in d.get("outhouse_establish_info") or []:
        if str(row.get("establish_type") or "") not in RESCUE_PET_FURNITURE:
            continue
        if row.get("build_tmp_data") not in (None, "", "null"):
            continue
        tmp = _rescue_build_tmp(row)
        if tmp:
            row["build_tmp_data"] = tmp
            n += 1
    return n


def _rescue_pets_due(d):
    for row in d.get("outhouse_establish_info") or []:
        if (str(row.get("establish_type") or "") in RESCUE_PET_FURNITURE
                and row.get("build_tmp_data") in (None, "", "null")):
            return True
    return False


def _outhouse_missing_rows(d):
    """room6/7 在 L1 里缺的 lv0 建筑行（按 establish_type 去重）。"""
    have = {str(r.get("establish_type"))
            for r in d.get("outhouse_establish_info") or []}
    out = []
    for r in _establish_table():
        if str(r.get("room_id")) not in ("6", "7"):
            continue
        if str(r.get("establish_lv")) != "0":
            continue
        etype = str(r.get("establish_type") or "")
        if not etype or etype in have:
            continue
        have.add(etype)
        out.append(r)
    return out


def _ensure_outhouse_rows(d):
    """补宿舍 6/7 号房间的 lv0 建筑行（幂等，返回本次补了几行）。

    L1 当前只有 1~5/9 等房间的 40 行，room6/7 **一行都没有**；客户端从
    Index/index 的 L1 原文读 outhouse_establish_info，缺行就看不到这两个房间
    的建筑（也无法点升级）。表源 = furniture_establish_info.json 的
    room_id ∈ {"6","7"} 且 establish_lv=="0" 的行（本会话实测 14 行）。
    行 schema 照 L1 既有行（id 用现有最大 id 递增）。
    """
    rows = d.get("outhouse_establish_info")
    if not isinstance(rows, list):
        rows = d["outhouse_establish_info"] = []
    missing = _outhouse_missing_rows(d)
    if not missing:
        return 0
    uid = str(state.ui(d).get("id") or "")
    nid = max([int(r.get("id") or 0) for r in rows] + [0]) + 1
    for r in missing:
        rows.append({
            "id": str(nid), "user_id": uid,
            "room_id": str(r.get("room_id") or ""),
            "establish_id": str(r.get("establish_id") or ""),
            "establish_type": str(r.get("establish_type") or ""),
            "furniture_id": str(r.get("furniture_id") or ""),
            "upgrade_establish_id": "0",
            "upgrade_starttime": "0",
            "build_starttime": "0",
            "build_num": "0",
            "build_tmp_data": None,
            "build_get_time": "0",
            "update_furniture_id": str(r.get("update_furniture_id") or ""),
            "furniture_postion": str(r.get("furniture_postion") or ""),
            "establish_lv": "0",
            "upgrade_coin": str(r.get("upgrade_coin") or "0"),
            "upgrade_time": str(r.get("upgrade_time") or "0"),
            "upgrade_condition": str(r.get("upgrade_condition") or "0"),
            "parameter_1": str(r.get("parameter_1") or ""),
            "parameter_2": str(r.get("parameter_2") or ""),
            "parameter_3": str(r.get("parameter_3") or ""),
        })
        nid += 1
    return len(missing)


def settle_outhouse_rows_now():
    """登录时补 room6/7 建筑行（没缺就不写盘）。

    由 settle_rescue_pets_now 内部调用（gfserver 已在 Index/index 的
    load_l1_text() 之前调它），因此不需要再改 gfserver.py。
    """
    d = state.load()
    if not _outhouse_missing_rows(d):
        return 0
    return state.mutate(_ensure_outhouse_rows,
                        "settleOuthouseRows: 补宿舍 6/7 号房间建筑行")


def settle_rescue_pets_now():
    """登录时的救助站结算（没缺就不写盘）。口径同 settle_fixes_now /
    settle_impulse_now，由 gfserver.py 的 Index/index 调用 ——
    outhouse_establish_info 就是随 Index/index 的 L1 原文下发的，必须在
    取 L1 文本之前补齐。这里顺带补 room6/7 的建筑行（S9），因为同一个
    L1 原文窗口只在这里能改到。"""
    d = state.load()
    need_pets = _rescue_pets_due(d)
    need_rows = bool(_outhouse_missing_rows(d))
    if not need_pets and not need_rows:
        return 0

    def apply(dd):
        n = settle_rescue_pets(dd)
        _ensure_outhouse_rows(dd)
        return n

    return state.mutate(apply, "settleRescuePets: 救助站/宿舍6-7建筑行")


def _establish_build_result(d):
    """可领养动物列表（Friend/dormInfo 的 establish_build_result）。

    **这才是 establish.pet 的数据源**（2026-10-13 反汇编定案，补上早前只写
    build_tmp_data 的缺口）：
      · DormData::ReadUserPet(0x2bdc250) 循环一个 JsonData 数组，逐元素
        `new PetInfo(元素)`（PetInfo::.ctor 0x2dffbe8 读 build_coin / gem /
        establish_type / furniture_id），再
        `Data::GetEstablishWithType(pet.establishType)` 拿到 establish 行，
        仅当 `pet.furnitureInfo != null` 时写 `[establish+0x38] = pet`；
      · PetInfo 的 4 个键与官方 Friend/dormInfo 样本 establish_build_result
        的每行**同形**（样本行：furniture_id/build_coin/gem/establish_type/
        pet_name/build_tmp_data[5 段]）。
    本服原先这一项恒回 []（handlers.dorm_info），而 build_tmp_data 只被
    Establish..ctor 用来置 canGet、不建 pet —— 所以 OnClickAdopt 读
    [establish+0x38] 仍是 null → NRE（crashlog 12:41 实证）。

    行值直接由 build_tmp_data 拆段而来（"furniture_id,build_coin,gem,
    establish_type,pet_name"），与官方样本逐字同形；只取救助站 4 个宠物房
    （RESCUE_PET_FURNITURE），与官方 dormInfo 样本的 4 行完全一致。
    """
    out = []
    for row in d.get("outhouse_establish_info") or []:
        if str(row.get("establish_type") or "") not in RESCUE_PET_FURNITURE:
            continue
        tmp = row.get("build_tmp_data")
        if tmp in (None, "", "null"):
            continue
        parts = str(tmp).split(",")
        if len(parts) < 5:
            continue
        out.append({"furniture_id": parts[0], "build_coin": parts[1],
                    "gem": parts[2], "establish_type": parts[3],
                    "pet_name": parts[4], "build_tmp_data": parts})
    return out


@handler("Friend/dormInfo")
def dorm_info(uid, req):
    """宿舍信息（M18 真数据版）。schema = 官方实抓样本 + 家具块。

    官方样本（samples.json）11 个键：info/in_mydorm_list/my_visit_list/
    build_coin_flag/current_build_coin/establish_build_result/
    reset_build_coin_data/notice/is_show_commander/is_use_commander/
    is_sangvis_show_gun；furniture_data=true 时多一个
    furniture_with_user_info（客户端宿舍场景/收纳库/编辑全靠它）。
    """
    if not l1().get("furniture_with_user_info"):
        state.mutate(_ensure_furniture, "Friend/dormInfo 初始化家具")


    elif _room_decoration_missing(l1()):
        # 普通房缺墙/地板行 → 一次性迁移（幂等；只在缺行时写盘，不进热路径）
        state.mutate(_ensure_room_decoration,
                     "Friend/dormInfo 补普通房墙/地板行")
    if _bc_needs_init(l1()):
        state.mutate(_ensure_bc, "Friend/dormInfo 修复缺失或无效计时")
    want = req.get("furniture_data")
    want = want if isinstance(want, bool) else str(want).lower() == "true"
    d = l1()
    # 响应里的 dorm_id：请求显式给了就用它，否则按 1 号房（与官方样本同形）。
    # 这里刻意不用 `_dorm_current_room(d)`：无参 dormInfo 只是通用信息探针，
    # 把「最后访问房间」回给客户端会偏离官方样本的响应语义（样本固定 1），
    # 而电池红点走的是 Index/home，不需要这个键。
    room = _req_dorm_room(req) or "1"
    # 记录最后访问的宿舍房间：电池红点（Index/home）只按它判断。
    # 只有请求显式带 dorm_id 才更新；无参 dormInfo 不得覆盖刚选中的房间。
    mark_room = _req_dorm_room(req)
    if mark_room and str(d.get(DORM_CUR_ROOM_KEY) or "") != mark_room:
        def _mark_room(dd):
            dd[DORM_CUR_ROOM_KEY] = mark_room
            return True
        state.mutate(_mark_room, "Friend/dormInfo 当前宿舍=%s" % mark_room)
    # build_coin_flag 不是布尔而是 int（FUSION_BATTERY_CONTRACT §5）：
    # RequestSelfDormInfo::SuccessJsonHandleData(0x28310D8) 把 get_Int 写进
    # Data+0xB8，Data.GetCurrentPeriodBatteryRemain(0x21BE2EC) 把这个**数值**
    # 当「本时段剩余电池数」显示；CanGetBuildCoinNow 只做 >0 判定。回 1 会把
    # 显示上限钉在 1。口径 = _bc_collectible（容器余量再钳 506 持有上限）。
    collectible = _bc_collectible(d, room)
    out = {
        "info": {"user_id": uid, "praise_num": "0", "visit_num": "0",
                 "dorm_id": room},
        "in_mydorm_list": [],
        "my_visit_list": [],
        "build_coin_flag": collectible,
        "current_build_coin": str(_bc_amount(d, room)),

        "establish_build_result": _establish_build_result(d),
        "reset_build_coin_data": [],
        "notice": {"is_view_notice": "1", "notice": ""},
        "is_show_commander": "0",
        "is_use_commander": "0",
        "is_sangvis_show_gun": "0",
    }
    if want:
        out["furniture_with_user_info"] = d.get("furniture_with_user_info") or []
    return out


@handler("Dorm/list")
def dorm_list(uid, req):
    """家具清单（收纳库/编辑用）。键同 dormInfo 的家具块。"""
    if not l1().get("furniture_with_user_info"):
        state.mutate(_ensure_furniture, "Dorm/list 初始化家具")
    elif _room_decoration_missing(l1()):
        state.mutate(_ensure_room_decoration, "Dorm/list 补普通房墙/地板行")
    return {"furniture_with_user_info": l1().get("furniture_with_user_info") or []}


@handler("Dorm/change")
def dorm_change(uid, req):
    """家具摆放保存（编辑模式点确认）。

    实抓形状（2026-10-08 19:09 真机）：
        {"dorm_id":1,"furn_pos":[[实例id,x,y],...]}
    客户端一次把**当前宿舍整个布局**发上来（含地板/墙纸的 0,0）；
    x,y = -1 表示这件家具被收回收纳库（dorm 置 0）。
    返回明文 []（与其它写端点一致的 ack 口径）。
    """
    room = str(req.get("dorm_id") or req.get("dormId") or "1")
    triples = []
    fp = req.get("furn_pos")
    if isinstance(fp, list):
        for item in fp:
            if isinstance(item, list) and len(item) >= 3:
                triples.append((str(item[0]), int(item[1]), int(item[2])))
            elif isinstance(item, dict):      # 兼容字典行
                triples.append((str(item.get("id")), int(item.get("x", -1)),
                                int(item.get("y", -1))))
    rows_req = None
    if not triples:
        for key in ("furniture_list", "furniture_with_user_info",
                    "change_list", "list", "furniture"):
            v = req.get(key)
            if isinstance(v, list) and v and isinstance(v[0], dict):
                rows_req = v
                break
        if rows_req is None and isinstance(req, dict) and "id" in req:
            rows_req = [req]
    if not triples and not rows_req:
        return []

    def apply(d):
        idx = {str(r.get("id")): r for r in d.get("furniture_with_user_info") or []}
        n = 0
        for fid, x, y in triples:
            tgt = idx.get(fid)
            if tgt is None:
                continue
            if x < 0 or y < 0:                # 收回收纳库
                tgt["dorm"] = "0"
                tgt["x"], tgt["y"] = -1, -1
            else:
                tgt["dorm"] = room
                tgt["x"], tgt["y"] = x, y
            n += 1
        for row in rows_req or []:
            tgt = idx.get(str(row.get("id")))
            if tgt is None:
                continue
            if "dorm" in row or "dorm_id" in row:
                tgt["dorm"] = str(row.get("dorm", row.get("dorm_id")))
            for a, b in (("x", "pos_x"), ("y", "pos_y")):
                if a in row:
                    tgt[a] = int(row[a])
                elif b in row:
                    tgt[a] = int(row[b])
            n += 1
        if n:
            _refresh_dorm_meta(d)
        return n

    n = state.mutate(apply, "Dorm/change 摆放变更")
    if n:
        state.log_note("Dorm/change 更新 %d 件家具位置（宿舍 %s）" % (n, room))
    # 响应必须是**字典**：DormController.RequestFurnitureChangeHandle(0x2bd953c)
    # 无条件调用 SettleDormFavor(0x2bca430)，后者第一句就是
    # jsonData['all_favorup_gun']；回数组会抛
    # `InvalidOperationException: Instance of JsonData is not a dictionary`
    # （2026-10-17 实机 logcat 实证：确认摆放后编辑模式卡死）。
    # 两个键各是「放置家具后好感提升」的行数组：
    #   all_favorup_gun[]     = {gun_with_user_id, favor_afteradd}
    #   all_favorup_sangvis[] = {sangvis_with_user_id, favor_afteradd}
    # 本地移植不做家具好感加成，回空数组即可。
    return {"all_favorup_gun": [], "all_favorup_sangvis": []}


@handler("Dorm/get_build_coin")
def dorm_get_build_coin(uid, req):
    """电池收集（宿舍里的电池容器）。请求实抓 {"v_user_id":"9900001","dorm_id":1}
    （注意客户端发的是 v_user_id，不是 user_id；dorm_id 兼容）。

    响应键（RequestGetBuildCoin::SuccessJsonHandleData VA 0x2e8d86c）：
      · build_coin  —— int，客户端 `buildCoin = Mathf::Min(buildCoin+build_coin,
                       Data::GetInt('build_coin_max')=9999)`（0x2e8d9cc）⇒ 服务端
                       必须按**总持有上限** 9999 钳位，不得超发（否则本地与存档脱勾）；
      · remain_coin —— int，客户端存 [this+0x48]（口径未定，沿用 0）；
      · build_coin_max —— 客户端那一处其实是 `Data::GetInt("build_coin_max")`
                       读 game_config（0x2e8d9b0），**不是响应键**；回它无害，保留。
    收取后 [this+0x44] = 本次实得（拼「+N」弹窗），所以 build_coin 要回**实付数**。

    累积口径见 _bc_hours：可收取窗口 10:00-13:59 / 18:00-23:59 内**不产出**，
    其余时间累积（计划批次3-12 已确认口径；速率按全宿舍舒适度合计）。

    记账（2026-10-19 定案）：电池是**道具 506**（item 表 code='Battery'；
    get_buildCoin 反汇编尾部 `mov w0,#0x1fa; b GameData::GetItem`，0x1fa=506），
    **不是** user_info.coin1。收取按 506 的总持有上限 9999 钳位；容器
    accrued = got - paid（余量留在容器里），paid==0 时**不动容器**（旧的
    「无条件清零」会让到上限后的电池白掉）。remain_coin 回容器余量。
    """
    # 实抓请求恒带 dorm_id（`{"v_user_id":"9900001","dorm_id":1}`）；它既是
    # 收取的房间，也是**当前所在房间**的唯一显式信号 → 一并更新红点口径。
    # 用 `_req_dorm_room` 校验：非数字/0 回退 1 号房，避免把脏值写进 L1
    # 后 `_dorm_current_room` 读回时与容器键不一致。
    room = _req_dorm_room(req) or "1"
    # 好友宿舍电池（v_user_id != 自己）：走每日领取分支，**不碰自己的**
    # 电池容器与最后访问房间（要求 3）。自己/无 v_user_id 保持原逻辑。
    # 自己的判断要同时认登录 uid 与社交 id（user_friend_info.f_userid），
    # 否则某些入口用社交 id 作为 v_user_id 会被误路由到好友分支。
    visit_uid = _arg_int(req.get("v_user_id") or req.get("v_userid")
                         or req.get("user_id"), 0) or 0
    own_uid = _arg_int(uid, 0) or 0
    if (visit_uid and visit_uid != own_uid
            and not _is_self_uid(state.load(), uid, visit_uid)):
        return _friend_battery_collect(uid, visit_uid, req)

    def apply(d):
        _ensure_bc(d)
        d[DORM_CUR_ROOM_KEY] = str(room)
        got = _bc_amount(d, room)
        have = _item_num(d, 506)
        paid = max(0, min(got, BUILD_COIN_MAX - have))
        if paid:
            state.add_item(d, 506, paid)
            st = d.setdefault("dorm_build_coin", {})
            # 余量留在容器：accrued = 本次没收走的电池；ts 推到现在（本时段已收）
            st[str(room)] = {"accrued": got - paid, "ts": state.now()}
            # 任务进度：电池收集（5189 battery_collect；carnival 的
            # battery_collect → Dorm-0，bingo 的 get_build_coin =「累计获得
            # 电池」）。只在真收到 paid>0 时记，到上限收 0 不算。
            _quest_tick(d, "battery_collect")
        return got, paid

    got, paid = state.mutate(apply, "Dorm/get_build_coin room=%s" % room)
    if paid:
        state.log_note("Dorm/get_build_coin 收集电池 +%d（容器 %d，持有上限 %d）"
                       % (paid, got, BUILD_COIN_MAX))
    elif got:
        state.log_note("Dorm/get_build_coin 电池已到持有上限 %d，本次实得 0（容器 %d 保留）"
                       % (BUILD_COIN_MAX, got))
    return {"build_coin": paid, "build_coin_max": BUILD_COIN_MAX,
            "remain_coin": max(0, got - paid)}


# ---------------------------------------------------------------- 备用宿舍（Dorm/spare_*）
# 三条路由都是 RequestUrls 的静态字段（字面量 idx 28901/28902/28903），客户端方法体
# 磁盘密文，从 tools/_seg_4.bin 反汇编：
#   Dorm/spare_name_list    RequestSpareRoomNameList::Request 0x262f4bc（只写 user_id）；
#                           SuccessJsonHandleData 0x262f660 = JsonData::get_IsArray(root)
#                           → Count(root) → 逐行 get_Item('dorm_spare_id').get_Int() +
#                           get_Item('dorm_name').get_String() → Dictionary<int,string>
#                           ⇒ **响应根必须是 JSON 数组**，行 = {dorm_spare_id:int, dorm_name:str}
#   Dorm/spare_name_modify  RequestSpareRoomRename::Request 0x262fa64（user_id/name/dorm_id）；
#                           SuccessJsonHandleData 0x262fca0 = 拿请求里的 dorm_id 去同一张
#                           Dictionary 查房（**查不到直接 return**）→ Contains('name')
#                           ⇒ 响应必须含 name，且该房间必须先在 spare_name_list 里出现过
#                           （注意字面量是 spare_name_modify，不是 spare_modify）
#   Dorm/spare_exchange     RequestSpareRoomSwap::Request 0x262ff14（user_id/dorm_spare_id/dorm_id）；
#                           SuccessHandleData 0x2630150 = WWW::get_text → CheckONE
#                           ⇒ **明文 ack**，必须进 gfserver.PLAIN_ACK_ROUTES（回 []）
#
# 房间号：user_info.maxdorm=10、maxdorm_spare=106（L1 与官方样本同值）⇒ 备用房 = 101..106。
# 默认装修：game_config `spare_dorm_decoration = "207:0|0,204:0|0"`（furniture_id:x|y）
# ⇒ 每间备用房放 207（5071 表 type=301 墙）与 204（type=101 地板）在 (0,0)。
# **白块根因**：服务端从没给 101..106 造过地板/墙行 —— DormController::LoadDorm
# (0x2bcb4a8) 先把 matWallBG/matFloorBG 的 mainTexture 置空，再只遍历**当前宿舍**的
# 家具行（type==301 → SwitchWall、==101 → SwitchFloor），没有这两行 → 材质保持 null
# → 房间整片白。
# L1 存储：`dorm_spare_info`（dict 键 = 房间号字符串，行 {dorm_spare_id, dorm_name}）——
# 没有官方样本，默认名取房间号本身（见本批 blocked）。
DORM_SPARE_BASE = 100        # 备用房 id = 101..maxdorm_spare（106）


def _dorm_spare_ids(d):
    """备用宿舍房间号（字符串）：maxdorm_spare(106) → 101..106；读不到就按 6 间。"""
    try:
        mx = int((state.ui(d)).get("maxdorm_spare") or 0)
    except (TypeError, ValueError):
        mx = 0
    if mx <= DORM_SPARE_BASE:
        mx = DORM_SPARE_BASE + 6
    return [str(r) for r in range(DORM_SPARE_BASE + 1, mx + 1)]


def _dorm_spare_rows(d):
    """L1 `dorm_spare_info`（dict 键 = 房间号）；缺行就补默认（默认名 = 房间号）。"""
    info = d.get("dorm_spare_info")
    if not isinstance(info, dict):
        info = d["dorm_spare_info"] = {}
    for rid in _dorm_spare_ids(d):
        row = info.get(rid)
        if not isinstance(row, dict):
            info[rid] = {"dorm_spare_id": rid, "dorm_name": rid}
    return info


def _spare_dorm_decoration():
    """game_config `spare_dorm_decoration` → [(furniture_id, x, y), …]。

    本档 = "207:0|0,204:0|0"（与 dorm_furniture_position_init 同构：id:x|y）。
    读不出来就退回同一对值（204 地板 / 207 墙，都放 (0,0)）。
    """
    out = []
    for part in _game_config_str("spare_dorm_decoration").split(","):
        kv = part.strip().split(":")
        if len(kv) != 2:
            continue
        xy = kv[1].split("|")
        try:
            out.append((int(kv[0]), int(xy[0]), int(xy[1])))
        except (ValueError, IndexError):
            continue
    return out or [(207, 0, 0), (204, 0, 0)]


def _ensure_spare_furniture(d):
    """给每间备用房补默认装修（幂等：该房已有同 furniture_id 的行就跳过）。

    白块的直接修法（缺墙/地板行 → LoadDorm 的 SwitchWall/SwitchFloor 不被调用 →
    材质 null → 整片白）。只在 spare_* 三个端点里调用（它们走 state.mutate），
    **不**放进 dormInfo 的热路径（dormInfo 用只读的 l1()，不能每次都写盘）。
    """
    rooms = _dorm_spare_ids(d)
    rows = d.get("furniture_with_user_info")
    if not isinstance(rows, list):
        rows = d["furniture_with_user_info"] = []
    have = set()
    nid = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            nid = max(nid, int(r.get("id") or 0))
        except (TypeError, ValueError):
            continue
        have.add((str(r.get("dorm")), str(r.get("furniture_id"))))
    added = 0
    for room in rooms:
        for fid, x, y in _spare_dorm_decoration():
            if (room, str(fid)) in have:
                continue
            nid += 1
            rows.append({"id": str(nid), "dorm": room, "x": x, "y": y,
                         "furniture_id": str(fid)})
            have.add((room, str(fid)))
            added += 1
    return added


def _room_decoration_missing(d):
    """只读：普通房 1..maxdorm 里缺墙(207)/地板(204)行的房间数（>0 即需迁移）。"""
    rows = d.get("furniture_with_user_info") or []
    try:
        count = _dorm_room_count(d)
    except Exception:                                  # noqa: BLE001
        return 0
    have = {(str(r.get("dorm")), str(r.get("furniture_id")))
            for r in rows if isinstance(r, dict)}
    missing = 0
    for room in range(1, count + 1):
        if (str(room), "207") not in have or (str(room), "204") not in have:
            missing += 1
    return missing


def _ensure_room_decoration(d):
    """给普通宿舍 1..maxdorm 每间补墙(207)/地板(204)行（幂等迁移）。

    白块根因（与备用房同型）：DormController::LoadDorm(0x2bcb4a8) 只遍历当前
    宿舍的家具行，type==301(墙 207) → SwitchWall、==101(地板 204) → SwitchFloor；
    普通房 3..10 在 L1 里零行 → 材质 null → 整片白。1 号房在
    FURNITURE_BASIC_INIT 里有 (204,0,0)/(207,0,0)，新行 x/y 参照 1 号房。
    行 id 沿 _ensure_spare_furniture 的自增口径（现有最大 id +1）。
    备用房 101..106 由 spare_* 端点的 _ensure_spare_furniture 负责，不重复。
    """
    count = _dorm_room_count(d)
    rows = d.get("furniture_with_user_info")
    if not isinstance(rows, list):
        rows = d["furniture_with_user_info"] = []
    have = set()
    nid = 0
    ref = {}          # furniture_id -> (x, y)，取 1 号房同行坐标
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            nid = max(nid, int(r.get("id") or 0))
        except (TypeError, ValueError):
            continue
        have.add((str(r.get("dorm")), str(r.get("furniture_id"))))
        if str(r.get("dorm")) == "1":
            try:
                ref[str(r.get("furniture_id"))] = (
                    int(r.get("x") or 0), int(r.get("y") or 0))
            except (TypeError, ValueError):
                pass
    added = 0
    for room in range(1, count + 1):
        if room == 1:                      # 1 号房由 _ensure_furniture 初始化
            continue
        for fid in ("207", "204"):         # 墙、地板（spare_dorm_decoration 同对）
            if (str(room), fid) in have:
                continue
            x, y = ref.get(fid, (0, 0))
            nid += 1
            rows.append({"id": str(nid), "dorm": str(room), "x": x, "y": y,
                         "furniture_id": fid})
            have.add((str(room), fid))
            added += 1
    if added:
        _refresh_dorm_meta(d)              # 新房舒适度/图鉴一起补齐
    return added


@handler("Dorm/spare_name_list")
def dorm_spare_name_list(uid, req):
    """备用宿舍名字表（请求 {"user_id":"9900001"}，实抓 requests.log:133458/138610，
    都紧跟 Friend/dormInfo 之后）。

    **响应根是 JSON 数组**（客户端 get_IsArray(root) → Count → 逐行读
    'dorm_spare_id'/'dorm_name'），行 = {dorm_spare_id:int, dorm_name:string}。
    行必须覆盖全部备用房：spare_name_modify 会拿 dorm_id 去这张表建好的
    Dictionary 查房，查不到就什么都不做。
    顺带把每间备用房的默认装修（204 地板 / 207 墙）补齐——这是宿舍白块的直接修法。
    """
    def apply(d):
        _ensure_spare_furniture(d)
        return _dorm_spare_rows(d)

    rows = state.mutate(apply, "Dorm/spare_name_list")
    out = []
    for rid in _dorm_spare_ids(state.load()):
        row = (rows or {}).get(rid) if isinstance(rows, dict) else None
        if not isinstance(row, dict):
            row = {"dorm_spare_id": rid, "dorm_name": rid}
        try:
            sid = int(row.get("dorm_spare_id") or rid)
        except (TypeError, ValueError):
            sid = int(rid)
        out.append({"dorm_spare_id": sid,
                    "dorm_name": str(row.get("dorm_name") or rid)})
    return out


@handler("Dorm/spare_name_modify")
def dorm_spare_name_modify(uid, req):
    """备用宿舍改名。请求 {user_id, name, dorm_id}（反汇编 RequestSpareRoomRename::
    Request 0x262fa64 依次写 user_id / name / dorm_id）。

    响应必须含 `name`：客户端 SuccessJsonHandleData(0x262fca0) 拿请求里的 dorm_id
    去 spare_name_list 建好的 Dictionary 查房，**查不到直接 return**（0x262fd74），
    查到才 Contains('name') 取值写回房名。所以房间必须先出现在 spare_name_list 里
    （本 handler 也会顺手补全该表）。
    """
    room = str(req.get("dorm_id") or req.get("dormId") or "")
    name = str(req.get("name") or "")

    def apply(d):
        _ensure_spare_furniture(d)
        info = _dorm_spare_rows(d)
        row = info.get(room)
        if not isinstance(row, dict):
            return None
        row["dorm_name"] = name
        return name

    out = state.mutate(apply, "Dorm/spare_name_modify room=%s name=%r"
                       % (room, name))
    if out is None:
        state.log_note("Dorm/spare_name_modify 无此备用房 room=%s（客户端会直接 return）"
                       % room)
        return {}
    return {"name": out}


@handler("Dorm/spare_exchange")
def dorm_spare_exchange(uid, req):
    """备用宿舍与普通宿舍互换装修。请求 {user_id, dorm_spare_id, dorm_id}
    （反汇编 RequestSpareRoomSwap::Request 0x262ff14）。

    **响应 = 明文 ack []**：SuccessHandleData(0x2630150) 是 WWW::get_text →
    ConnectionController::CheckONE，不解析响应体（已登记 gfserver.PLAIN_ACK_ROUTES，
    否则弹「程序运行错误」）。

    语义：类名 RequestSpareRoomSwap + 两个入参 ⇒ **互换两间房的家具归属**
    （dorm=="<备用房>" 的行改成 dorm=="<普通房>"，反之亦然；x/y/furniture_id 不动）。
    """
    spare = str(req.get("dorm_spare_id") or "")
    room = str(req.get("dorm_id") or req.get("dormId") or "")

    def apply(d):
        _ensure_spare_furniture(d)
        if not spare or not room or spare == room:
            return 0
        rows = d.get("furniture_with_user_info") or []
        n = 0
        for r in rows:
            if not isinstance(r, dict):
                continue
            cur = str(r.get("dorm"))
            if cur == spare:
                r["dorm"] = room
                n += 1
            elif cur == room:
                r["dorm"] = spare
                n += 1
        return n

    n = state.mutate(apply, "Dorm/spare_exchange spare=%s room=%s" % (spare, room))
    if not n:
        state.log_note("Dorm/spare_exchange 无家具可换 spare=%s room=%s" % (spare, room))
    else:
        state.log_note("Dorm/spare_exchange 互换 %d 行家具 spare=%s room=%s"
                       % (n, spare, room))
    return []


_EXTRA_SKINS = None
# 每个采购池「年份自身」的皮肤 id 集合（仅预览时更新，下单使用请求内快照）。
# 注意：不含只为限时兑换额外挂到最新池的 _extra_gasha_skins() 历史皮肤。
_POOL_NATIVE_SKINS = {}


def _gasha_grant_gift(d, gid, num):
    """重复皮肤分解补偿的礼物入账：gift_with_user_info 行形 {item_id, number}，
    与 server/handlers_impl/explore.py 的 _chess_grant_gift 同口径（这里写小
    helper，避免跨模块 import 循环依赖）。"""
    gifts = d.setdefault("gift_with_user_info", [])
    for r in gifts:
        if isinstance(r, dict) and str(r.get("item_id")) == str(gid):
            r["number"] = str(int(r.get("number") or 0) + int(num))
            return r
    row = {"item_id": str(gid), "number": str(int(num))}
    gifts.append(row)
    return row


def _gasha_prize_weight(p, displayable=None):
    """抽奖候选权重：家具沿用 max(1, 6-rank)；皮肤按客户端可展示名单分档。"""
    if int(p["item_type"]) == 2:
        if displayable is None:
            displayable = _extra_gasha_skins()
        if int(p["item_id"]) in displayable:
            return GASHA_SKIN_WEIGHT_OK
        return GASHA_SKIN_WEIGHT_RISK
    return max(1, 6 - _furniture_rank(p["item_id"]))


def _extra_gasha_skins():
    """「客户端能完整展示」的皮肤 id 名单（tools/gen_gasha_skin_ok.py 生成）。

    有 `<code>_nom` 正常包的移动端原生皮肤：立绘、spine、兑换全通（实机验证）。
    PC 时代重打包的皮肤客户端不加载它的 spine 包，点开会 NRE 并拖垮兑换按钮。
    """
    global _EXTRA_SKINS
    if _EXTRA_SKINS is None:
        try:
            p = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "data", "gasha_skin_ok.json")
            with open(p, encoding="utf-8") as f:
                _EXTRA_SKINS = {int(x) for x in json.load(f)}
        except Exception:
            _EXTRA_SKINS = set()
    return _EXTRA_SKINS


def _gasha_pools(*, purchase=False, include_owned_blackcard=False):
    """采购池 + 奖品清单（按家具套装年份分池）。

    下单时额外返回本次生成的年份皮肤集合，不依赖共享预览缓存，不写预览日志。
    池内奖品两类：
      item_type 1 = 家具（furniture.classes ∈ 该年份的套装）
      item_type 2 = 皮肤（skin.class_id ∈ 该年份的套装；class_id 就是套装 id）

    皮肤归属的实证：skin.json 的 class_id 落在 furniture_classes.id 上
    （老皮 301-310 → 套装 4，新皮 11701-11705 → 套装 114 NewYear2025），
    实机「卡池预览」的「装扮礼物」区就是拿 reward_list 里 item_type==2 的行
    铺出来的 —— 以前池子里一条皮都没有，预览里只剩黑卡货架那 60 张 2016
    万圣节礼物，跟当前池子对不上（用户报的「显示有误」）。
    """
    global _GASHA_LOWSTAR_LOGGED, _POOL_NATIVE_SKINS
    # handlers.py 拆成 facade 后，测试改的是 facade 上的同名属性
    # （handlers.GASHA_LOWSTAR_ENABLED / handlerse._GASHA_LOWSTAR_LOGGED）；
    # 拆分前它们与实现同模块。这里优先读已加载的 facade，并在置位时同步写回
    # facade，保持 verify_plan2 item28 的 LOWSTAR=0 对照与日志重臂仍生效；
    # 未加载 facade（生产外单测本模块）时回落到本模块默认值。
    _facade = sys.modules.get("handlers")
    lowstar = (getattr(_facade, "GASHA_LOWSTAR_ENABLED", None)
               if _facade else None)
    if lowstar is None:
        lowstar = GASHA_LOWSTAR_ENABLED
    lowstar = bool(lowstar)
    log_done = (getattr(_facade, "_GASHA_LOWSTAR_LOGGED", None)
                if _facade else None)
    if log_done is None:
        log_done = _GASHA_LOWSTAR_LOGGED
    log_done = bool(log_done)
    classes = stc("furniture_classes")
    years, class_year = {}, {}
    for c in classes:
        if int(c.get("is_showed") or 0) != 1:
            continue
        y = int(c.get("years") or 0)
        class_year[int(c["id"])] = y
        if y > 0:
            years.setdefault(y, set()).add(int(c["id"]))
    # 皮肤按 class_id 归套装（skin.class_id = furniture_classes.id）
    skins_by_year = {}
    for s in _skin_rows():
        if int(s.get("is_hidden") or 0) == 1:
            continue
        y = class_year.get(int(s.get("class_id") or 0))
        if y:
            skins_by_year.setdefault(y, []).append(int(s["id"]))
    native = {y: set(skins_by_year.get(y, ())) for y in years}
    if not purchase:
        # 仅供预览工具读取，保留 facade 对同一字典的引用。
        _POOL_NATIVE_SKINS.clear()
        _POOL_NATIVE_SKINS.update(native)
    pools, prizes, pid = [], [], 0
    newest = max(years) if years else 0
    for y in sorted(years, reverse=True):
        # type 2 = 限时采购：客户端才会显示「限时」标签 + 左下角的
        # 「限时兑换」按钮（PrizeExchangeBtn）和兑换券张数；type 1 = 常驻，
        # 这两个 UI 都不出现（实机对照过）。把最新一年当成本期活动池。
        banner = GASHA_BANNERS.get(y, GASHA_BANNER)
        pools.append({"id": y, "name": "%d 年家具采购" % y,
                      "type": 2 if y == newest else 1,
                      "start_time": "2016-01-01 00:00:00",
                      "end_time": "2037-12-31 23:59:59",
                      "banner": banner, "preview": banner,
                      "price_1": GASHA_PRICE_1, "price_10": GASHA_PRICE_10,
                      "sort": y})
        for f in _furniture_rows():
            if int(f["classes"]) not in years[y]:
                continue
            pid += 1
            prizes.append({"id": pid, "item_id": int(f["id"]), "item_type": 1,
                           "pool": str(y), "exchange_cost": GASHA_EXCHANGE_COST,
                           "is_exchange": 1, "blackcard_exchange_cost": 0,
                           "is_blackcard_exchange": 0})
        for sid in skins_by_year.get(y, []):
            pid += 1
            prizes.append({"id": pid, "item_id": sid, "item_type": 2,
                           "pool": str(y), "exchange_cost": SKIN_EXCHANGE_COST,
                           "is_exchange": 1, "blackcard_exchange_cost": 0,
                           "is_blackcard_exchange": 0})
        if y == newest:
            # 限时池额外挂一批「客户端能完整展示」的装扮（有 `<code>_nom` 正常包的
            # 移动端原生皮肤）。PC 时代重打包的皮肤（11601..11705 这批）客户端不
            # 加载它的 spine 包 → UpdateSkin 在 sharedMaterial 空检查处抛 NRE →
            # 点击回调中断 → 兑换目标设置不上 → 兑换按钮静默失败（实机 2026-10-08）。
            # 名单由 tools/gen_gasha_skin_ok.py 生成。
            have = {p["item_id"] for p in prizes
                    if p["item_type"] == 2 and str(p["pool"]) == str(y)}
            for sid in sorted(_extra_gasha_skins()):
                if sid in have:
                    continue
                pid += 1
                prizes.append({"id": pid, "item_id": sid, "item_type": 2,
                               "pool": str(y), "exchange_cost": SKIN_EXCHANGE_COST,
                               "is_exchange": 1, "blackcard_exchange_cost": 0,
                               "is_blackcard_exchange": 0})
            # 低星补充（2026-10-19）：最新限时池只含当年（2025）的 rank5 套装，
            # 3/4★ 家具在数据里只存在于 2016-2020，所以按「2023-2024 年份
            # ∪ rank3/4」并集补进本池（数据事实见文件头 GASHA_EXTRA_* 注释）。
            # GF_GASHA_LOWSTAR=0 时退回官方年份池（仅对照用）。
            # 抽奖权重沿用 max(1, 6-rank)（rank3=3 / rank4=2 / rank5=1）。
            have_fur = {p["item_id"] for p in prizes
                        if p["item_type"] == 1 and str(p["pool"]) == str(y)}
            extra_classes, year_classes, rank_classes = set(), set(), set()
            if lowstar:
                for c in classes:
                    if int(c.get("is_showed") or 0) != 1:
                        continue
                    if int(c.get("years") or 0) in GASHA_EXTRA_YEARS:
                        year_classes.add(int(c["id"]))
                    if int(c.get("rank") or 0) in GASHA_EXTRA_RANKS:
                        rank_classes.add(int(c["id"]))
                extra_classes = year_classes | rank_classes
            add_year = add_rank = 0
            for f in _furniture_rows():
                fid = int(f["id"])
                if int(f["classes"]) not in extra_classes or fid in have_fur:
                    continue
                have_fur.add(fid)
                if int(f["classes"]) in year_classes:
                    add_year += 1
                else:
                    add_rank += 1
                pid += 1
                prizes.append({"id": pid, "item_id": fid, "item_type": 1,
                               "pool": str(y), "exchange_cost": GASHA_EXCHANGE_COST,
                               "is_exchange": 1, "blackcard_exchange_cost": 0,
                               "is_blackcard_exchange": 0})
            if not purchase and lowstar and not log_done and (add_year or add_rank):
                _GASHA_LOWSTAR_LOGGED = True
                log_done = True
                if _facade:
                    setattr(_facade, "_GASHA_LOWSTAR_LOGGED", True)
                state.log_note(
                    "Dorm/gasha %s 低星补充: year=%d rank=%d "
                    "(GF_GASHA_LOWSTAR=1)" % (y, add_year, add_rank))
    # 黑卡货架的行**必须**混在 reward_list 里：客户端根本不请求
    # Dorm/black_exchange_list（实机日志实证：打开黑卡商城只读已加载的
    # GashaPrize 列表，把黑卡行摘出去 → 商城整片空白）。它们 pool="1"，
    # 抽奖/兑换券兑换都按年份筛 pool，不会串进来。
    for p in _blackcard_stock(include_owned=include_owned_blackcard):
        p = dict(p)
        p["id"] += pid  # 固定偏移，保留已拥有皮肤的空位
        prizes.append(p)
    selected = current_theme()
    if selected[0]:
        pools, prizes = procurement.add_pool(
            selected, pools, prizes, _furniture_rows(), _skin_rows(),
            GASHA_BANNER, GASHA_EXCHANGE_COST, SKIN_EXCHANGE_COST)
    if purchase:
        return pools, prizes, native
    return pools, prizes


def _blackcard_stock(*, include_owned=False):
    """黑卡商城在售品（pool = BLACKCARD_POOL）。

    两个货架：
      家具 = BLACKCARD_STOCK_YEARS 那几年的套装 + 最新一年（老套装开档就全
             送给玩家了，界面上全是「已获取」点不动，只有最新套装有真能换的）
      装扮 = 5048 黑卡渠道，先编号再隐藏已拥有项。兑换查完整表，重发不串号。
    这些行由 _gasha_pools() 追加进 reward_list（商城只认已加载的奖品列表）。
    每行都带 GashaPrize::.ctor 的 8 个键（id/item_id/item_type/pool/
    exchange_cost/is_exchange/blackcard_exchange_cost/is_blackcard_exchange），
    pool 含 "1" 才会被 BindToGashaBlack 收进黑卡页。
    """
    years = set(BLACKCARD_STOCK_YEARS)
    all_years = {int(c.get("years") or 0) for c in stc("furniture_classes")}
    if all_years:
        years.add(max(all_years))
    prizes, pid = [], 0
    for y in sorted(years, reverse=True):
        for f in _furniture_rows():
            c = _furniture_class(int(f["classes"]))
            if not c or int(c.get("years") or 0) != y:
                continue
            pid += 1
            cost = 2 if _furniture_rank(int(f["id"])) >= 5 else 1
            prizes.append({"id": pid, "item_id": int(f["id"]), "item_type": 1,
                           "pool": BLACKCARD_POOL, "exchange_cost": 0,
                           "is_exchange": 0, "blackcard_exchange_cost": cost,
                           "is_blackcard_exchange": 1})
    owned = set() if include_owned else {str(k) for k in (l1().get("skin_with_user_info") or {})}
    for sid in _blackcard_skins():
        pid += 1
        if str(sid) in owned:
            continue
        prizes.append({"id": pid, "item_id": int(sid), "item_type": 2,
                       "pool": BLACKCARD_POOL, "exchange_cost": 0,
                       "is_exchange": 0,
                       "blackcard_exchange_cost": BLACKCARD_SKIN_COST,
                       "is_blackcard_exchange": 1})
    return prizes


def _blackcard_prizes():
    """黑卡商城在售品（pool 含 1 的行）。"""
    return _blackcard_stock()


@handler("Dorm/gasha")
def dorm_gasha(uid, req):
    """宿舍采购数据。键：activity_list / reward_list / gasha_exchange_list /
    gasha_id / exchange_tickets（GashaponController.RequestGashaDataHandle）。

    主题池可选，开启时置顶。年份池及黑卡行的原有奖品编号保留。

    gasha_exchange_list 不是奖品表，是**每个池子的兑换券计数**：
    反汇编里它被逐行读 `gasha_id` / `exchange_tickets` 两个键，然后
    UserInfo.SetGashaPoolExchangeCoinByPoolId(gasha_id, 张数)。
    以前这里错回成奖品数组 → 每行都缺键读成 0 → 所有池子的兑换券都是 0，
    采购页底部那排「兑换」（PrizeExchangeBtn）就不显示。
    """
    pools, prizes = _gasha_pools()
    d = l1()
    state.mutate(_ensure_blackcard, "Dorm/gasha 补黑卡碎片")
    d = l1()
    cur = pools[0]["id"] if pools else 0
    tickets = _item_num(d, ITEM_EXCHANGE_COIN)
    return {"activity_list": pools,
            "reward_list": prizes,
            "gasha_exchange_list": [{"gasha_id": p["id"],
                                     "exchange_tickets": tickets}
                                    for p in pools],
            "gasha_id": cur,
            "exchange_tickets": tickets}


_OUTFIT_RATE_PATH = os.path.join(BASE, "data", "outfit_rate.json")
_OUTFIT_RATE_LOCK = threading.Lock()


def outfit_rate_bp():
    # Integer basis points: 200 = 2%. Read once per purchase.
    try:
        with open(_OUTFIT_RATE_PATH, encoding="utf-8") as f:
            value = json.load(f)["basis_points"]
        if type(value) is int and 0 <= value <= 10000:
            return value
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return 200


def current_theme():
    return procurement.selected(_OUTFIT_RATE_PATH)


def save_outfit_rate(percent, selection=None):
    import re
    if not isinstance(percent, str) or not re.fullmatch(r"[0-9]{1,3}(?:[.][0-9]{1,2})?", percent):
        raise ValueError("percent")
    whole, _, frac = percent.partition(".")
    bp = int(whole)*100 + int(frac.ljust(2, "0"))
    if bp > 10000:
        raise ValueError("percent")
    with _OUTFIT_RATE_LOCK:
        selection = current_theme() if selection is None else procurement.validate(*selection)
        tmp = _OUTFIT_RATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"basis_points": bp, "theme": selection}, f)
        os.replace(tmp, _OUTFIT_RATE_PATH)
    return bp


class _GashaRejected(Exception):
    """在 state.mutate 保存前中止，并保留同一把锁内读到的券余额。"""

    def __init__(self, d):
        super().__init__()
        self.balance = _item_num(d, ITEM_EXCHANGE_COIN)


@handler("Dorm/gasha_draw")
def dorm_gasha_draw(uid, req):
    """采购抽奖。请求：gasha_id / draw_type(1|10)，兼容 11 表示十连。

    抽取份数：单抽 1 份；十连放 10 份 + **赠送 1 份 = 11 份**（num=11）。
    候选池 = 该池家具 + 该池「年份自身」的皮肤（皮肤可直接抽出）。

    响应键（RequestDrawRewardHandle 反汇编 + 实机定案）：
      furniture[] = 本次全部奖品行（家具与皮肤各占一行）：
        id               = **奖品 id**（Dorm/gasha reward_list 行的 id）——


                           客户端拿它查 GashaPrize 表，GetReward 0x3499ab8
                           按 item_type 分派（1=家具 / 2=皮肤）；给家具 id
                           会查空，排序时 NRE
        num              = 1
        decompose /
        decompose_list   = 重复标记 / 行内分解清单（置空，券走顶层固定赠送）
        dorm_with_user_id= 本次的唯一实例 id（重复行也要烧一个新号；客户端
                           Dictionary 去重，撞号会抛异常中断结算）
      皮肤行（item_type=2）同样占 furniture[] 一行，演出由这一行驱动
      （GetReward/CheckSkinShow 扫描奖品行），但不写 furniture_with_user_info；
      未拥有写 skin_with_user_info，已拥有给 gift_with_user_info +1。

      exchange_tickets = 结算后的持券总数，客户端直接覆盖当前池计数。
      cosmetic / decompose = []。本地奖池不发额外头像道具。
      GetReward 已按每条装扮奖品调用 GetGift(1)，额外分解会重复发礼物，
      还会将 cosmetic_item 当头像道具传入头像框，不能放皮肤 id。

    兑换券口径（2026-10-19）：**固定赠送**单抽 1、十连 11，与抽到多少重复
    家具/皮肤无关。重复家具不再逐件 +1 券。重复行仍带新鲜 dorm_with_user_id，
    但 decompose_list 置空，防止客户端按本地分解再入账一次兑换券。

    过场动画取证（未改响应，先记录）：客户端请求
      GET .../android3060/<hash>atlasclipsgashapon.ab
      GET .../android3060/<hash>atlasclipsgashaponnew.ab
    requests.log:19774-19775 / 19926-19927 曾 404；后续 33616-33617、
    58983-58984、92770-92771、153658-153659 已 200（135612B / 116689B，
    走 gfserver 的 basename 后缀路由）。两个 .ab 已在
    data/cdn/android3060/（8d501969...atlasclipsgashapon.ab /
    88ebf88a...atlasclipsgashaponnew.ab）。**不要猜响应键/资源名**；若实机
    仍不播，先反汇编 RequestDrawRewardHandle / Gashapon 控制器再补键。
    """
    pool = _arg_int(str(req.get("gasha_id", req.get("gashaId", ""))))
    count = str(req.get("draw_type", req.get("drawType", 1)))
    draw = {"1": 1, "10": 10, "11": 10}.get(count)
    pools, prizes, native = _gasha_pools(purchase=True)
    if not draw or not any(p["id"] == pool for p in pools):
        d = state.load()
        return {"furniture": [], "cosmetic": [], "cosmetic_item": [],
                "decompose": [], "decompose_list": [], "gift_id": 0,
                "num": 0, "exchange_tickets": _item_num(d, ITEM_EXCHANGE_COIN),
                "purchase_coin": _item_num(d, ITEM_FURNITURE_COIN)}
    cand = [p for p in prizes if int(p["pool"]) == pool and int(p["item_type"]) == 1]
    outfits = [p for p in prizes if int(p["pool"]) == pool and int(p["item_type"]) == 2]
    if pool in native:
        outfits = [p for p in outfits if int(p["item_id"]) in native[pool]]
    rate_bp = outfit_rate_bp()


    cost = GASHA_PRICE_10 if draw == 10 else GASHA_PRICE_1
    # 十连 = 10 抽 + 赠送 1 抽，共 11 份（单抽 1 份）。
    n = tickets = draw + (1 if draw == 10 else 0)

    import random

    displayable = _extra_gasha_skins()
    skin_weights = [_gasha_prize_weight(p, displayable) for p in outfits]
    weights = [_gasha_prize_weight(p, displayable) for p in cand]
    stats = {"new_fur": 0, "new_skin": 0, "dup_skin": 0}

    def apply(d):
        if not (cand or outfits) or _item_num(d, ITEM_FURNITURE_COIN) < cost:
            raise _GashaRejected(d)
        state.add_item(d, ITEM_FURNITURE_COIN, -cost)
        _rb_tick(d, "consume_furniture_coin", n=cost)
        rows = d.setdefault("furniture_with_user_info", [])
        owned = {int(r.get("furniture_id") or 0) for r in rows}
        skins = d.get("skin_with_user_info")
        if not isinstance(skins, dict):
            skins = d["skin_with_user_info"] = {}
        # 实例 id 用持久计数器：烧掉的号（重复行）也要占位，否则下一次抽奖会
        # 复用同一个号，而客户端本地家具表里那个号还在 → 又撞「重复id」。
        next_id = max([int(r.get("id") or 0) for r in rows]
                      + [int(d.get("furniture_id_seq") or 0)]) + 1


        got_fur = []
        for _ in range(n):
            if outfits and (not cand or random.randrange(10000) < rate_bp):
                p = random.choices(outfits, weights=skin_weights, k=1)[0]
            else:
                p = random.choices(cand, weights=weights, k=1)[0]

            if int(p["item_type"]) == 2:
                # 皮肤行：客户端把 furniture[] 当全部奖品列表，按奖品 id 查
                # GashaPrize，item_type==2 → CheckSkinShow 皮肤演出 +
                # item_id 查 5087 表 GetGift。所以皮肤也占一行、占掉一个
                # 唯一 dorm_with_user_id，但不写 furniture_with_user_info。
                sid = int(p["item_id"])
                if str(sid) in skins:              # 已拥有 → 分解成礼物补偿
                    _gasha_grant_gift(d, sid, 1)
                    got_fur.append({"id": p["id"], "num": 1, "decompose": 1,
                                    "decompose_list": [],
                                    "dorm_with_user_id": next_id})
                    stats["dup_skin"] += 1
                else:                              # 未拥有 → 入皮肤库 + 演出
                    state.add_skin(d, sid)
                    # 不要把 sid 塞进顶层 cosmetic：客户端把 cosmetic 当 item id
                    # 数组逐项 GameData::AddItem(id, 1)，皮肤 id 不在 item 表里
                    # （2026-12-16 实机 logcat），会抛 ArgumentOutOfRangeException
                    # 并中断整单演出。皮肤演出由下面这行 furniture[] 的
                    # item_type==2 奖品行（id=奖品 id）驱动。
                    got_fur.append({"id": p["id"], "num": 1, "decompose": 0,
                                    "decompose_list": [],
                                    "dorm_with_user_id": next_id})
                    stats["new_skin"] += 1
                next_id += 1
                continue
            fid = int(p["item_id"])
            if fid in owned:                       # 重复 → 分解（不再额外给券）
                # 重复行**也要**给一个新鲜的 dorm_with_user_id：客户端把它当家具
                # **实例 id**（GetReward → new Furniture(id) → UserInfo 家具表
                # tBaseDatas.Add），撞上已有实例就抛「数据中存在重复id！」中断结算；
                # 省略该键时客户端用 Random.Range(0,1000) 顶替，实测撞到 491。
                # 这里只烧号，不入 furniture_with_user_info（不真的给家具）。
                # decompose_list 置空：兑换券已由下面的固定赠送统一入账，
                # 非空会让客户端再算一遍重复奖励。
                got_fur.append({"id": p["id"], "num": 1, "decompose": 1,
                                "decompose_list": [],
                                "dorm_with_user_id": next_id})
                next_id += 1
                continue
            owned.add(fid)
            rows.append({"id": str(next_id), "dorm": "0", "x": -1, "y": -1,
                         "furniture_id": str(fid)})
            got_fur.append({"id": p["id"], "num": 1, "decompose": 0,
                            "decompose_list": [], "dorm_with_user_id": next_id})
            next_id += 1
            stats["new_fur"] += 1
        # 单抽 +1、十连 +11，奖励增量与原生回调需要的余额分开。
        state.add_item(d, ITEM_EXCHANGE_COIN, tickets)
        d["furniture_id_seq"] = next_id - 1
        _refresh_dorm_meta(d)
        _quest_tick(d, "procurement", n=max(1, draw))
        return {"furniture": got_fur, "cosmetic": [],
                "cosmetic_item": [], "decompose": [],
                "decompose_list": [], "gift_id": 0,
                "num": n, "exchange_tickets": _item_num(d, ITEM_EXCHANGE_COIN),
                "purchase_coin": _item_num(d, ITEM_FURNITURE_COIN)}

    try:
        res = state.mutate(apply, "Dorm/gasha_draw pool=%s x%d" % (pool, draw))
    except _GashaRejected as exc:
        return {"furniture": [], "cosmetic": [], "cosmetic_item": [],
                "decompose": [], "decompose_list": [], "gift_id": 0,
                "num": 0, "exchange_tickets": exc.balance}

    state.log_note("Dorm/gasha_draw pool=%s 抽 %d 得 %d 新家具 / %d 新皮肤"
                   " / %d 重复皮肤，兑换券 +%d"
                   % (pool, n, stats["new_fur"], stats["new_skin"],
                      stats["dup_skin"], tickets))

    return res


@handler("Dorm/gasha_exchange")
def dorm_gasha_exchange(uid, req):
    """兑换券兑换：用兑换券换池子里的家具或皮肤（直接解锁皮肤）。

    原生回调读取 dorm_with_user_id 和 exchange_tickets；exchange_skin 保留给本地调用方。
    失败时保留当前余额，由网关拒绝进入成功回调。
    """
    pools, prizes, _ = _gasha_pools(purchase=True)
    # 506 的 id 是奖品行号。黑卡行号可能和另一池的 item_id 相同。
    field = "item_id" if "item_id" in req and "prize_id" not in req and "id" not in req else "id"
    want = str(req.get("prize_id", req.get(field, "")))
    gid = str(req.get("gasha_id", req.get("gashaId", "")))
    valid_ids = {str(p["id"]) for p in pools}

    def apply(d):
        prize = next((p for p in prizes if str(p[field]) == want
                      and p["pool"] in valid_ids and (not gid or p["pool"] == gid)), None)
        if prize is None:
            raise _GashaRejected(d)
        cost = int(prize.get("exchange_cost") or GASHA_EXCHANGE_COST)
        if _item_num(d, ITEM_EXCHANGE_COIN) < cost:
            raise _GashaRejected(d)
        if int(prize["item_type"]) == 2 and str(prize["item_id"]) in (d.get("skin_with_user_info") or {}):
            raise _GashaRejected(d)
        state.add_item(d, ITEM_EXCHANGE_COIN, -cost)
        if int(prize["item_type"]) == 2:            # 皮肤 → 直接进皮肤库
            skins = d.setdefault("skin_with_user_info", {})
            sid = str(prize["item_id"])
            skins[sid] = {"skin_id": sid, "user_id": str(uid), "is_read": "0"}
            return 0, _item_num(d, ITEM_EXCHANGE_COIN), int(prize["item_id"])
        rows = d.setdefault("furniture_with_user_info", [])
        next_id = max([int(r.get("id") or 0) for r in rows]
                      + [int(d.get("furniture_id_seq") or 0)]) + 1
        rows.append({"id": str(next_id), "dorm": "0", "x": -1, "y": -1,
                     "furniture_id": str(prize["item_id"])})
        d["furniture_id_seq"] = next_id
        _refresh_dorm_meta(d)
        return next_id, _item_num(d, ITEM_EXCHANGE_COIN), 0

    try:
        res = state.mutate(apply, "Dorm/gasha_exchange prize=%s" % want)
    except _GashaRejected as exc:
        return {"dorm_with_user_id": 0, "exchange_skin": 0,
                "exchange_tickets": exc.balance}
    if res[2]:
        state.log_note("Dorm/gasha_exchange 换得皮肤 prize=%s 皮肤=%s" % (want, res[2]))
    else:
        state.log_note("Dorm/gasha_exchange 换得家具 prize=%s" % want)
    return {"dorm_with_user_id": res[0], "exchange_skin": res[2],
            "exchange_tickets": res[1]}


# ------------------------------------------------- 黑卡商城（Dorm/black_exchange*）

def _ensure_blackcard(d):
    """开档一次性发黑卡碎片（道具 54）。客户端按 pieces/10 算「有几张黑卡」，
    不够就点不动兑换按钮（RequestExchangeBlackCard.SuccessJsonHandleData
    本地那套账：n = pieces / BlackCardpiece_Num）。只发一次，之后靠玩家自己攒。"""
    if d.get("blackcard_granted"):
        return False
    cur = _item_num(d, ITEM_BLACKCARD_PIECE)
    if cur < BLACKCARD_STOCK_MIN:
        state.add_item(d, ITEM_BLACKCARD_PIECE, BLACKCARD_STOCK_MIN - cur)
    _sync_blackcard_mirror(d)
    d["blackcard_granted"] = 1
    return True


def _sync_blackcard_mirror(d):
    """user_info.blackCardPieces / blackCardExchange ← 道具 54 / 43 的镜像。

    INDEX_SKIN_CONTRACT §6.4：客户端 GunStateSkinPage 的兑换判定读
    UserInfo.get_blackCardPieces()/get_blackCardExchange()（0x2fe664c/0x2fe66b4），
    不是直接读背包；L1 原本没有这两个 user_info 键 → 黑卡页四个数字全是 0，
    兑换按钮恒判「张数不足」。这里以道具行为唯一真源做镜像（黑卡碎片 54、
    黑卡本体 43），每次登录/主页同步；返回是否有改动。
    """
    u = state.ui(d)
    pieces = str(_item_num(d, ITEM_BLACKCARD_PIECE))
    cards = str(_item_num(d, ITEM_SKIN_EXCHANGE))
    changed = False
    if str(u.get("blackCardPieces")) != pieces:
        u["blackCardPieces"] = pieces
        changed = True
    if str(u.get("blackCardExchange")) != cards:
        u["blackCardExchange"] = cards
        changed = True
    return changed


def _blackcard_mirror_due(d):
    u = state.ui(d)
    return (str(u.get("blackCardPieces"))
            != str(_item_num(d, ITEM_BLACKCARD_PIECE))
            or str(u.get("blackCardExchange"))
            != str(_item_num(d, ITEM_SKIN_EXCHANGE)))


def settle_blackcard_mirror(d):
    """登录/主页的黑卡镜像同步（幂等）。"""
    _sync_blackcard_mirror(d)
    return 1


def settle_blackcard_mirror_now():
    """没差异就不写盘。"""
    if not _blackcard_mirror_due(state.load()):
        return 0
    return state.mutate(settle_blackcard_mirror,
                        "settleBlackcardMirror: 黑卡碎片/黑卡镜像")


# ================================================================ 好友系统（Round 17）
# 数据源：
#   · server/data/friends.json —— PC 客户端内存截流得到的 Friend/list 原样
#     （99 个好友）。其中只有 5 行带 Friend/visit 详情（detail_known=true），
#     其余 94 行没有 card_id/homebg_id/intro/teams/fairy/medal；这些字段按
#     0 / "" / [] 下发，不拿别的玩家数据或 5061 配置顶替。
#   · server/data/friend_state.json —— 每日点赞/好友电池领取状态（北京日切，
#     原子写 + 模块锁）。纯运行时状态，可随时删除。
#   · L1 user_friend_info —— **自己**的名片（Friend/set* 落这里）。
FRIENDS_FILE = os.path.join(BASE, "data", "friends.json")
# 验收脚本可用 GF_FRIEND_STATE_FILE 指向临时文件，不污染真实每日状态。
FRIEND_STATE_FILE = (os.environ.get("GF_FRIEND_STATE_FILE")
                     or os.path.join(BASE, "data", "friend_state.json"))
FRIEND_STATE_TMP = FRIEND_STATE_FILE + ".tmp"
ITEM_FRIEND_POINTS = 508          # Friend_points：点赞好友 +10
ITEM_BATTERY = 506                # Battery：好友宿舍电池
FRIEND_PRAISE_REWARD = 10
FRIEND_DAILY_MAX = 10             # 点赞/电池各自每日总上限
# 自己名片 teams 的兜底行数（L1 user_friend_info.team_info 缺失时才用）。
# 好友梯队**不**按这个值补齐：官方 friends.json 的真实队伍是 5 人
# （202572/2495412/3222776/3222137/650677 的 team_info 均为 5 人），
# 客户端 9 槽 UI 对不足 9 人本来就会填空槽（契约 §5.6）。
FRIEND_TEAM_SIZE = 6
# 好友梯队单组最多下发的行数。原来按「客户端 9 槽成员栏」写死 9，但 2026-11-05
# 从官方客户端抓到的真实 sangvis_with_friend_available 最多 14 行（好友
# 496654），枪行最多 10 行（两个 5 人组）。下发的行**不会再被截断**：官方
# 客户端自己就收这份数据，截断只会让真实队员少人。留 16 只防脏数据把数组撑爆。
FRIEND_TEAM_MAX_ROWS = 16
# DeploymentUIFriendItem.InitFriend 的**枪队**成员栏是硬编码 5 槽：运行时
# 反汇编 0x2520954 `add w20,w20,#1` / 0x2520958 `cmp w20,#6` / `b.ne` →
# 循环 i=1..5 调 BaseTeam.get_Item(i)（0x5632c9c）；进入点 0x2520654 直接进
# 循环体，前后都没有 Count 守卫。枪队缺任意一键就抛 KeyNotFoundException，
# 整行渲染中断（成员区空白、妖精也不显示，r30 实机 2-6 的失败即此）。
# 因此**枪队分支**的 1 队/2 队都必须凑满 location 1..5 这 5 个键。
# 铁血分支不同：0x252046c 先建 SangvisTeam 并写 Friend+0x60，0x25204e4-
# 0x25204f4 先取 Count 再循环（9 槽），缺人走 SetEnemptyIcon，不按 1..5
# 补位；所以有真实铁血行时不再发 group1 枪行。
FRIEND_TEAM_SLOTS = 5
# 名片收集率（UserCard 的 *_collect_info Double 字段，契约 §1.4 get_Double）
# 的图鉴总数：由 friends.json 5 份 detail_known 采样的 count/ratio 反推，
# 全部整除一致 —— gun 296/418、330/418、214/418、417/418、372/418；
# furniture 737/2600、691/2600、138/2600、420/2600、1024/2600；
# fairy 23/41、28/41、14/41、39/41、33/41。94 个无详情行只有计数没有比例，
# 按同分母派生，不能把计数 300 直接当 300.0 的比例下发（r30 实机越界）。
GUN_COLLECT_TOTAL = 418
FURNITURE_COLLECT_TOTAL = 2600
FAIRY_COLLECT_TOTAL = 41


def _collect_ratio(count, total):
    """收集计数 → 0..1 的 Double 比例（UserCard *_collect_info 字段）。"""
    count = _fi_int(count, 0)
    if count <= 0 or total <= 0:
        return 0.0
    return min(float(count) / float(total), 1.0)
_friend_lock = threading.RLock()
_friend_cache = {"mtime": None, "rows": [], "by_uid": {}}


def _friends_load():
    """friends.json → (原顺序行, uid→行)；mtime 热加载。"""
    with _friend_lock:
        try:
            mtime = os.path.getmtime(FRIENDS_FILE)
        except OSError:
            return [], {}
        if _friend_cache["mtime"] != mtime:
            with open(FRIENDS_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            rows = [x for x in raw if isinstance(x, dict)] \
                if isinstance(raw, list) else []
            by_uid = {}
            for r in rows:
                fu = _fi_int(r.get("uid") or r.get("f_userid"), 0)
                if fu and fu not in by_uid:
                    by_uid[fu] = r
            _friend_cache.update({"mtime": mtime, "rows": rows,
                                  "by_uid": by_uid})
        return list(_friend_cache["rows"]), dict(_friend_cache["by_uid"])


def _friend_by_uid(fuid):
    """好友行；查不到回 None。"""
    return _friends_load()[1].get(_fi_int(fuid, 0))


def _self_friend_uid(d):
    """自己的社交 id（L1 user_friend_info.f_userid，缺失回 user_info 的 id）。"""
    fi = d.get("user_friend_info") or {}
    ui = d.get("user_info") or {}
    return _fi_int(fi.get("f_userid") or ui.get("user_id") or ui.get("id"), 0)


def _is_self_uid(d, uid, fuid):
    """请求的好友 id 是否指向自己（社交 id 或登录 uid 任一相同）。"""
    fuid = _fi_int(fuid, 0)
    if not fuid:
        return False
    return fuid in {_self_friend_uid(d), _fi_int(uid, 0),
                    _fi_int((d.get("user_info") or {}).get("id"), 0)}


def _medal_rows(fr):
    """好友 → UserCard.medal / medal_with_user（元素类型严格按契约）。"""
    medals = []
    for m in fr.get("medal") or []:
        if not isinstance(m, dict):
            continue
        mid = _fi_int(m.get("id"), 0)
        if not mid:
            continue
        medals.append({"first_time": str(m.get("first_time") or ""),
                       "last_time": str(m.get("last_time") or ""),
                       "update_time": str(m.get("update_time") or ""),
                       "id": mid, "num": _fi_int(m.get("num"), 0)})
    with_user = []
    for m in fr.get("medal_with_user") or []:
        if not isinstance(m, dict):
            continue
        mid = _fi_int(m.get("medal_id") or m.get("id"), 0)
        if not mid:
            continue
        with_user.append({"first_time": str(m.get("first_time") or ""),
                          "last_time": str(m.get("last_time") or ""),
                          "update_time": str(m.get("update_time") or ""),
                          "medal_id": mid,
                          "num": _fi_int(m.get("num"), 0)})
    if not with_user and medals:
        with_user = [{"first_time": m["first_time"],
                      "last_time": m["last_time"],
                      "update_time": m["update_time"],
                      "medal_id": m["id"], "num": m["num"]}
                     for m in medals]
    return medals, with_user


_GUN_REQUIRED_INT_KEYS = (
    "gun_id", "skin", "location", "position", "pow", "hit", "dodge", "rate",
    "number", "skill1", "skill2")

# 官方 PC 好友 team_info 行**可能不带**的可选键（客户端 Gun::.ctor 对它们
# 全有 Contains 守卫，见 docs/_round17_contracts.md §6.3）。好友通道用
# strict=True 时只在源行确实带该键时才下发；这样不会把官方缺失的
# is_locked/can_click/team_id 等补成显式的 false/0。
_GUN_OPTIONAL_INT_KEYS = (
    "special_effect", "soul_bond_time", "can_click", "team_id", "life",
    "ammo", "mre", "if_modification", "favor", "gun_exp", "equip1",
    "equip2", "equip3", "equip4")

_GUN_INT_KEYS = _GUN_REQUIRED_INT_KEYS + _GUN_OPTIONAL_INT_KEYS


def _gun_row(src, user_id=None, group_id=None, idx=0, strict=False):
    """一行枪 → GF.Battle.Gun ctor 能读的字段（数值全部转 int）。

    user_id 是 Long、group_id 是团队分组（1=枪队 / 2=铁血队），两者在
    `guns_with_friend_available` 里都是**查表键**，字符串数字虽然客户端
    也能 Convert，但本轮按契约要求统一成真 int。

    strict=True：好友 team_info / teamGuns 用。只下发源行实际存在的可选
    键——官方 PC 好友行没有 is_locked / can_click / team_id / life / ammo /
    mre 等，客户端有 Contains 守卫，缺省才与官方样本一致；旧实现给合成行
    显式写 is_locked=true，会让支援队员显示成锁定/不可点（r31 审计）。
    """
    src = src if isinstance(src, dict) else {}
    uid = _fi_int(user_id if user_id is not None else src.get("user_id"), 0)
    gid = _fi_int(group_id if group_id is not None else src.get("group_id"), 1)
    iid = _fi_int(src.get("id") or src.get("gun_with_user_id"), 0)
    row = {"id": iid, "user_id": uid, "group_id": gid,
           "gun_with_user_id": iid}
    defaults = {
        "gun_id": 0, "skin": 0, "location": idx + 1, "position": idx + 1,
        "pow": 0, "hit": 0, "dodge": 0, "rate": 0, "number": 5,
        "skill1": 10, "skill2": 0, "special_effect": 0, "soul_bond_time": 0,
        "can_click": 0, "life": 365, "ammo": 5, "mre": 10,
        "if_modification": 0, "favor": 1000000, "gun_exp": 3263300,
        "equip1": 0, "equip2": 0, "equip3": 0, "equip4": 0,
    }
    for key in _GUN_INT_KEYS:
        if key == "user_id":
            continue
        if strict and key not in _GUN_REQUIRED_INT_KEYS and key not in src:
            continue
        row[key] = _fi_int(src.get(key), defaults.get(key, 0))
    # 官方好友行带 gun_level / zone_id，但这两个键不在 _GUN_INT_KEYS 里，
    # 旧实现直接丢掉 → 客户端拿不到等级，支援梯队里所有人形都退回默认等级
    # （用户反馈「等级有很大差别」的直接原因之一，2026-11-05 抓包实证：
    #  official team_info 有 "gun_level":"119"，我们下发 22 个键里没有它）。
    # 只在源行确实带该键时透传，避免给玩家自己的枪行塞 gun_level=0。
    for key in ("gun_level", "zone_id"):
        if key in src:
            row[key] = _fi_int(src.get(key), 0)
    for key in ("soul_bond", "is_locked", "is_collect"):
        if not strict or key in src:
            row[key] = bool(_fi_int(src.get(key), 0))
    row["location"] = max(1, row["location"])
    row["position"] = max(1, row["position"])
    # 实机 2026-11-04 15:30:57 InvalidCastException「JsonData doesn't hold a
    # string」在 GF.Battle.Gun..ctor：反汇编 0x2c32a84/0x2c32ae0/... 显示
    # pow/hit/dodge/rate/number/skill1/skill2 走 op_Explicit(string)+
    # Convert.ToInt32，必须发**数字字符串**；发 JSON number 会抛异常。
    for key in ("pow", "hit", "dodge", "rate", "number", "skill1", "skill2"):
        row[key] = str(_fi_int(row.get(key), defaults.get(key, 0)))
    return row


def _fairy_row(src, user_id=0, group_id=1, idx=0):
    """一行妖精；group_id 供 fairy_with_friend_info 的内层分组。"""
    src = src if isinstance(src, dict) else {}
    uid = _fi_int(user_id if user_id else src.get("user_id"), 0)
    gid = _fi_int(group_id if group_id else src.get("group_id"), 1)
    fid = _fi_int(src.get("id") or src.get("fairy_with_user_id"), 0)
    row = {
        "id": fid, "fairy_with_user_id": fid, "user_id": uid,
        "group_id": gid, "fairy_id": _fi_int(src.get("fairy_id"), 0),
        "fairy_lv": _fi_int(src.get("fairy_lv"), 1),
        "fairy_exp": _fi_int(src.get("fairy_exp"), 0),
        "quality_lv": _fi_int(src.get("quality_lv"), 1),
        "quality_exp": _fi_int(src.get("quality_exp"), 0),
        "skill_lv": _fi_int(src.get("skill_lv"), 1),
        "passive_skill": _fi_int(src.get("passive_skill"), 0),
        "equip_id": _fi_int(src.get("equip_id"), 0),
        "skin": _fi_int(src.get("skin"), 0),
        "mod": _fi_int(src.get("mod"), 0),
        "is_locked": bool(_fi_int(src.get("is_locked"), 0)),
        "is_collect": bool(_fi_int(src.get("is_collect"), 0)),
        "type": idx + 1,
    }
    return row


def _player_gun_pool(d):
    rows = d.get("gun_with_user_info") or []
    return [r for r in rows if isinstance(r, dict)] \
        if isinstance(rows, list) else []


def _friend_team_fill_row(group_id, slot, fuid, pool, min_level=0):
    """好友梯队补位行：真实数据缺这个槽位时用的占位队员。

    只借玩家枪池一把枪的外观/等级字段，实例 id 换成
    780000000+fuid*10+(group_id-1)*5+(slot-1)（Long 且 <2^31，与真实
    gun_with_user_id 隔离，1 队/2 队也不会撞键）；location/position 强制
    写成槽位号 —— 客户端按 **location** 建队字典（官方真实行 location 恒
    1..5、position 7..19，而 InitFriend 读的键是 1..5）。
    不写 is_locked/team_id（客户端对这两个键有 Contains 守卫，缺省才
    不会被画成锁定/不可点）。

    min_level>1 时改借池里同档位、等级不低于 min_level 的枪：teamGuns
    门禁要求补位行不得带 gun_level=1（用户反馈的「1 级假人形」就是这些
    7.8 亿段补位行）。teamGuns 与 reinforce 枪队兜底都传 2；
    Friend/usercard 的占位行保持默认 0。
    """
    src = {}
    if pool:
        i = (int(fuid) + int(group_id) * 7 + int(slot) * 13) % len(pool)
        base = pool[i]
        if isinstance(base, dict):
            src = dict(base)
        if min_level > 1:
            # 固定步长保证同一好友/槽位每次结果一致；池里没有高等级枪时
            # 保留上面的原选择。
            for step in range(len(pool)):
                cand = pool[(i + step) % len(pool)]
                if (isinstance(cand, dict)
                        and _fi_int(cand.get("gun_level"), 0) >= min_level):
                    src = dict(cand)
                    break
    src["id"] = (780000000 + int(fuid) * 10
                 + (int(group_id) - 1) * 5 + int(slot) - 1)
    src["location"] = slot
    src["position"] = slot
    for k in ("is_locked", "team_id", "can_click"):
        src.pop(k, None)
    return _gun_row(src, user_id=fuid, group_id=group_id,
                    idx=slot - 1, strict=True)


def _friend_team_gun_rows(fr, group_id, pool=None, min_level=0):
    """好友某分组的枪队成员行；**保证凑满 location 1..5（FRIEND_TEAM_SLOTS）**。

    关键点（docs/_round17_contracts.md §5.5/§6.2）：客户端按行内 `user_id`
    去 Friend 字典查好友，再按 `group_id` 挂到 Friend+0x68/+0x70；因此
    user_id 必须是**好友自己的 uid**，不能是 0（旧实现的预设枪行就是因此
    永远建不出队）。

    为什么必须补齐（2026-11-05 运行时反汇编定案）：DeploymentUIFriendItem
    .InitFriend 的**枪队**分支固定循环 i=1..5 调 `BaseTeam.get_Item(i)`，
    没有 Count 守卫（0x2520954/0x2520958；进入点 0x2520654 直接进循环体）。
    朋友没有 team 数据时字典是空的 → 第一次 get_Item(1) 就抛
    KeyNotFoundException → 整行渲染中断，成员区空白、妖精也不显示。r30
    实机 2-6 支援面板「17 个好友行成员区全空」就是这么来的（当时刚把 94
    人的补位行删掉）。铁血分支不适用这条：0x25204e4-0x25204f4 先取 Count
    再走 9 槽循环，缺人用 SetEnemptyIcon，不要求 1..5 齐全；有真实
    group1 铁血行时 `_friend_team_guns_payload` 也不会再调本函数补枪队。

    真实行优先，缺的槽位用 _friend_team_fill_row 补；有脏数据（location
    重复/越界）时也只保证 1..5 齐全，不挤掉真实行。min_level 透传给补位行
    （teamGuns 传 2，保证补位行不带 gun_level=1；其他调用方保持默认 0）。
    """
    fuid = _fi_int(fr.get("uid") or fr.get("f_userid"), 0)
    if not fuid:
        return []
    rows = []
    used = set()
    for t in fr.get("teams") or []:
        if not isinstance(t, dict):
            continue
        if _fi_int(t.get("group_id"), 1) != group_id:
            continue
        if _fi_int(t.get("gun_id"), 0) <= 0:
            continue
        row = _gun_row(t, user_id=fuid, group_id=group_id,
                       idx=len(rows), strict=True)
        loc = _fi_int(row.get("location"), 0)
        if 1 <= loc <= FRIEND_TEAM_SLOTS:
            if loc in used:
                continue          # location 是队字典的键，重复行会被覆盖
            used.add(loc)
        rows.append(row)
        if len(rows) >= FRIEND_TEAM_MAX_ROWS:
            break
    for slot in range(1, FRIEND_TEAM_SLOTS + 1):
        if slot in used:
            continue
        rows.append(_friend_team_fill_row(group_id, slot, fuid, pool or [],
                                          min_level=min_level))
    rows.sort(key=lambda r: _fi_int(r.get("location"), 0))
    return rows


_SANGVIS_INT_KEYS = (
    "sangvis_id", "sangvis_level", "sangvis_exp", "sangvis_advance",
    "sangvis_resolution", "sangvis_resolution_level", "sangvis_shape_n",
    "sangvis_is_special", "skill1", "skill2", "skill3", "skill_advance",
    "chip1", "chip2", "can_click", "favor", "favor_toplimit", "max_favor",
    "life", "sign", "soul_bond_time", "skin", "special_effect",
    "location", "position")


def _friend_sangvis_row(src, fuid, idx):
    """一行铁血 → SangvisGun ctor 行（user_id/group_id + 已知数值字段）。

    好友/玩家 sangvis_info 的字段直接沿用（friends.json 采集自客户端）。
    SangvisGun::.ctor 对 location/position 有 Contains 读取（0x3158b38/
    0x3158b98），必须透传；sangvis_chips 映射为 SangvisChipData 行
    （至少保留 chip_slot/chip_id），不能无脑置空。
    """
    src = src if isinstance(src, dict) else {}
    sid = _fi_int(src.get("id") or src.get("sangvis_with_user_id"), 0)
    chips = []
    for c in src.get("sangvis_chips") or []:
        if not isinstance(c, dict):
            continue
        chips.append({
            "user_id": _fi_int(fuid, 0),
            "sangvis_with_user_id": sid,
            "sangvis_with_friend_id": sid,
            "chip_slot": _fi_int(c.get("chip_slot"), 0),
            "chip_id": _fi_int(c.get("chip_id"), 0),
            "dev_time": _fi_int(c.get("dev_time"), 0),
        })
    row = {
        "id": sid or (760000000 + int(fuid) * 100 + int(idx)),
        "sangvis_with_user_id": sid,
        "user_id": _fi_int(fuid, 0),
        # 官方 sangvis_with_friend_available 的行 group_id 是 1/2 混排
        # （2026-11-05 抓包：191 行 group_id=1、185 行 group_id=2）。旧实现
        # 一律写 2，会把 191 行真实行挪进夜战组；这里按源行透传，缺省才回 2。
        "group_id": _fi_int(src.get("group_id"), 2) or 2,
        "sangvis_chips": chips,
    }
    # 官方好友 sangvis_info 行带 soul_bond，不带 is_locked/is_collect；
    # 与 _gun_row(strict=True) 同口径：源行没有就不显式下发。
    for key in ("soul_bond", "is_locked", "is_collect"):
        if key in src:
            row[key] = bool(_fi_int(src.get(key), 0))
    defaults = {"sangvis_id": 0, "sangvis_level": 1, "sangvis_exp": 0,
                "sangvis_advance": 0, "sangvis_resolution": 0,
                "sangvis_resolution_level": 0, "sangvis_shape_n": 0,
                "sangvis_is_special": 0, "skill1": 10, "skill2": 0,
                "skill3": 0, "skill_advance": 0, "chip1": 0, "chip2": 0,
                "can_click": 0, "favor": 0, "favor_toplimit": 1000000,
                "max_favor": 1000000, "life": 1000, "sign": 0,
                "soul_bond_time": 0, "skin": 0, "special_effect": 0,
                "location": idx + 1, "position": idx + 1}
    for key in _SANGVIS_INT_KEYS:
        row[key] = _fi_int(src.get(key), defaults.get(key, 0))
    # SangvisGun::.ctor 0x31583c4 对 skill1/skill2/skill3/skill_advance
    # 走 get_String（0x3158d9c/0x3158e40/0x3158eb8/0x3158f80），必须发字符串。
    for key in ("skill1", "skill2", "skill3", "skill_advance"):
        row[key] = str(_fi_int(row.get(key), defaults.get(key, 0)))
    return row


def _friend_team_sangvis_rows(fr):
    """好友的**真实**铁血队行（只读 friends.json 的 sangvis_info，不补齐）。

    契约（§6.4）：好友的铁血队由 `sangvis_with_friend_available` 行构建，
    不能拿 `guns_with_friend_available` 的枪行冒充。没有 sangvis_info 的
    好友返回 []（该好友没有可展示的铁血队，而不是伪造一个）。

    旧实现用玩家自己的 sangvis 池补到 6 行（760000000 段实例 id）。r26
    实机 SangvisGun..ctor 在客户端静态字典上 KeyNotFoundException 8 次/
    响应，补出来的枪 id 并不保证在本客户端静态表里；现在只发好友
    friends.json 里的原始行，不再从玩家池补人。
    """
    fuid = _fi_int(fr.get("uid") or fr.get("f_userid"), 0)
    if not fuid:
        return []
    rows = []
    for s in fr.get("sangvis_info") or []:
        if not isinstance(s, dict):
            continue
        if _fi_int(s.get("sangvis_id"), 0) <= 0:
            continue
        rows.append(_friend_sangvis_row(s, fuid, len(rows)))
        if len(rows) >= FRIEND_TEAM_MAX_ROWS:
            break
    return rows


def _friend_fairy_groups(d, fr):
    """好友妖精 → {1: [昼行], 2: [夜行]}（fairy_with_friend_info 内层数组）。"""
    fuid = _fi_int(fr.get("uid") or fr.get("f_userid"), 0)
    out = {1: [], 2: []}
    src = fr.get("fairy") or []
    for f in src if isinstance(src, list) else []:
        if not isinstance(f, dict):
            continue
        gid = _fi_int(f.get("group_id"), 1)
        if gid not in out:
            gid = 1
        out[gid].append(_fairy_row(f, user_id=fuid, group_id=gid,
                                   idx=len(out[gid])))
    # 没有详情的好友保持空数组：friends.json 采集时就没有这 94 人的妖精，
    # 不拿玩家自己的妖精冒充（详情缺失的字段一律 0/""/[] 的口径）。
    return out


def _friend_team_info(fr, d):
    """Friend/list / Friend/usercard 的 team_info（Gun ctor 行数组）。

    只回 friends.json 里的真实 teams（与 teamGuns 的 row 集合一致），
    不补齐、不伪造；Gun 行按官方样本的键集下发（strict=True，缺
    is_locked/can_click/team_id 等可选键）。
    """
    fuid = _fi_int(fr.get("uid") or fr.get("f_userid"), 0)
    if not fuid:
        return []
    rows = []
    for t in fr.get("teams") or []:
        if not isinstance(t, dict):
            continue
        if _fi_int(t.get("gun_id"), 0) <= 0:
            continue
        gid = _fi_int(t.get("group_id"), 1)
        rows.append(_gun_row(t, user_id=fuid, group_id=gid,
                             idx=len(rows), strict=True))
    # 只有 5 个好友带真实 team_info；其余 94 人没有这份数据 → 空数组，
    # 不用玩家自己的枪冒充好友名片（与 friends.json 的 detail_known 口径一致）。
    return rows


def _friend_card_team_info(fr, d):
    """Friend/usercard 的 team_info：真实行优先，无详情好友用**确定性占位**。

    ⚠ 占位声明：94 个 detail_known=false 的好友在 friends.json 里没有
    teams（采集时客户端就没给），下面补出来的 10 行**不是好友的真实配队**，
    只是让名片成员区有确定性内容。口径与支援梯队完全一致（同
    `_friend_team_gun_rows`，见 Friend/teamGuns 的 24928/24937）：
      · 确定性：同一好友每次请求行完全相同；
      · 实例 id 走隔离段：780000000 + fuid*10 + (group_id-1)*5 + (slot-1)
        （`_friend_team_fill_row`，不会撞真实 gun_with_user_id）；
      · user_id=好友 uid、group_id=1/2、location/position 各 1..5；
      · 只走 `_gun_row(strict=True)`，不写 is_locked/team_id/can_click。
    真实行存在时原样返回 `_friend_team_info`（5 个详情好友的 35 行不变）。

    只给 Friend/usercard 用：Friend/list 的 99 行若各加 10 行会把列表响应
    显著撑大，且支援成员列表走 Friend/teamGuns，不读好友列表里的 team_info。
    空枪池时返回 []：`_friend_team_fill_row` 在无池时会生成 gun_id=0 的行，
    Gun::.ctor 会在客户端静态表上 KeyNotFound（r26 实证），宁可不补。
    """
    rows = _friend_team_info(fr, d)
    if rows:
        return rows
    pool = _player_gun_pool(d)
    if not pool:
        return []
    return (_friend_team_gun_rows(fr, 1, pool)
            + _friend_team_gun_rows(fr, 2, pool))


def _friend_sangvis_info(fr):
    """Usercard/Friend/list 的 sangvis_info 行（SangvisGun ctor 字段）。

    与 teamGuns 的 `sangvis_with_friend_available` 共用 _friend_sangvis_row：
    location/position 与 sangvis_chips（chip_slot/chip_id）都要透传。
    """
    fuid = _fi_int(fr.get("uid") or fr.get("f_userid"), 0)
    if not fuid:
        return []
    out = []
    for s in fr.get("sangvis_info") or []:
        if not isinstance(s, dict):
            continue
        if _fi_int(s.get("sangvis_id"), 0) <= 0:
            continue
        out.append(_friend_sangvis_row(s, fuid, len(out)))
        if len(out) >= FRIEND_TEAM_MAX_ROWS:
            break
    return out


def _self_commander_info(d, fi):
    """自己的 CommanderInfo（commander_with_user_info + user_adjutant_multi）。"""
    cw = d.get("commander_with_user_info") or {}
    if not isinstance(cw, dict):
        cw = {}
    ci = fi.get("commander_info")
    ci = dict(ci) if isinstance(ci, dict) else {}
    for key in ("commander_emoji", "commander_title", "dressed",
                "preset1", "preset2", "preset3", "preset4"):
        if ci.get(key) in (None, "") and cw.get(key) not in (None, ""):
            ci[key] = cw.get(key)
    multi = d.get("user_adjutant_multi") or {}
    singles = multi.get("single") if isinstance(multi, dict) else []
    for a in singles or []:
        if not isinstance(a, dict):
            continue
        typ = str(a.get("target_type") or "0")
        if typ == "1" and not ci.get("adjutant"):
            ci["adjutant"] = "%s,%s,%s" % (
                a.get("target_id") or 0, a.get("skin_id") or 0,
                a.get("mod") or 0)
        elif typ == "2" and not ci.get("adjutant_sangvis"):
            ci["adjutant_sangvis"] = "%s,%s" % (
                a.get("target_id") or 0, a.get("skin_id") or 0)
        elif typ == "3" and not ci.get("adjutant_fairy"):
            ci["adjutant_fairy"] = "%s,%s" % (
                a.get("target_id") or 0, a.get("skin_id") or 0)
    return ci


def _self_friend_record(d):
    """L1 的自己和社交名片 → 与 friends.json 同形的记录（供 usercard）。"""
    fi = d.get("user_friend_info") or {}
    if not isinstance(fi, dict):
        fi = {}
    ui = d.get("user_info") or {}
    fuid = _self_friend_uid(d)
    ds = d.get("dorm_score_info") or {}
    collect = _fi_int(ds.get("collection_count"), 0) if isinstance(ds, dict) else 0
    # 收集图鉴计数：gun_collect 是逗号分隔的枪 id 串（_fi_int 必然 ValueError
    # 回 0），要取段数；家具/妖精用 L1 的 *_collect_info 列表长度。
    gun_collect_n = len([x for x in str(ui.get("gun_collect") or "").split(",")
                         if x.strip()])
    fcollect_src = d.get("furniture_collect_info")
    furniture_collect_n = (len(fcollect_src)
                           if isinstance(fcollect_src, (list, dict))
                           else _fi_int(fi.get("furniture_collect"), collect))
    fairy_src = d.get("fairy_collect_info")
    fairy_collect_n = (len(fairy_src)
                       if isinstance(fairy_src, (list, dict)) else 0)
    commander = _self_commander_info(d, fi)
    rec = {
        "uid": fuid, "f_userid": fuid,
        "name": str(fi.get("name") or ui.get("name") or ""),
        "lv": _fi_int(fi.get("lv") or ui.get("lv"), 1) or 1,
        "headpic_id": _fi_int(fi.get("headpic_id"), 0),
        "frame_id": _fi_int(fi.get("frame_id"), 0),
        "card_id": _fi_int(fi.get("card_id"), 0),
        "homebg_id": _fi_int(fi.get("homebg_id"), 0),
        "intro": str(fi.get("intro") or ""),
        "max_dorm": _fi_int(fi.get("max_dorm") or ui.get("maxdorm"), 10) or 10,
        "dorm_id": _fi_int(fi.get("dorm_id"), 0),
        "gender": _fi_int(fi.get("gender") or ui.get("gender"), 0),
        "gun_collect": gun_collect_n,
        "furniture_collect": furniture_collect_n,
        "fairy_collect_info": _collect_ratio(fairy_collect_n,
                                             FAIRY_COLLECT_TOTAL),
        "is_return_user": _fi_int(fi.get("is_return_user"), 0),
        "is_vehicle_visit": _fi_int(fi.get("is_vehicle_visit"), 0),
        "vehicle_id": _fi_int(fi.get("vehicle_id"), 0),
        "medal": fi.get("medal") or [],
        "medal_with_user": fi.get("medal_with_user") or [],
        "medal_is_visible": _fi_int(fi.get("medal_is_visible"), 1),
        "dressed": str(fi.get("dressed") or commander.get("dressed") or ""),
        "commander_emoji": _fi_int(
            fi.get("commander_emoji") or commander.get("commander_emoji"), 0),
        "commander_info": commander,
        "sangvis_info": fi.get("sangvis_info") or [],
        "last_login": _fi_int(fi.get("homepage_time"), state.now()),
    }
    teams = fi.get("team_info")
    if isinstance(teams, list):
        rec["teams"] = teams
    else:
        rec["teams"] = [
            {"id": 700000000 + fuid * 10 + i,
             "gun_id": _fi_int(g.get("gun_id"), 0),
             "skin": _fi_int(g.get("skin"), 0), "group_id": 1,
             "location": i + 1, "position": i + 1, "is_locked": 1}
            for i, g in enumerate(_player_gun_pool(d)[:FRIEND_TEAM_SIZE])]
    fairy = fi.get("fairy_info")
    if isinstance(fairy, list):
        rec["fairy"] = fairy
    else:
        pool = d.get("fairy_with_user_info") or {}
        base = next(iter(pool.values()), None) if isinstance(pool, dict) else (
            pool[0] if isinstance(pool, list) and pool else None)
        rec["fairy"] = [dict(base, group_id=1)] if isinstance(base, dict) else []
    return rec


def _friend_card_payload(d, fuid, uid=""):
    """Friend/usercard 响应（UserCard::.ctor 0x377bc90 的全部根键）。"""
    fuid = _fi_int(fuid, 0)
    own = _is_self_uid(d, uid, fuid)
    if own:
        fr = _self_friend_record(d)
    else:
        fr = _friend_by_uid(fuid)
        if fr is None:
            fr = {}
    medals, medals_user = _medal_rows(fr)
    fairy = _friend_fairy_groups(d, fr)
    # 无详情好友（94 人）的 team_info 用确定性占位（见函数 docstring）；
    # 5 个详情好友有真实 teams，保持原样。
    # 自己可能只展示铁血，空枪队不能按无详情好友补位。
    team_info = _friend_team_info(fr, d) if own else _friend_card_team_info(fr, d)
    # 94 个无详情好友里 65 人只在 commander_info 里带 dressed/commander_emoji
    # （Friend/list 采集的指挥官信息），根键上没有。名片与 Friend/visit 用同一
    # 取法，避免同一好友参观页有服装层、名片页却是空串/0（r30 审计）。
    commander = _friend_commander_info(fr)
    return {
        "borrow_team_today": _fi_int(fr.get("borrow_team_today"), 0),
        "f_userid": fuid,
        "name": str(fr.get("name") or ""),
        "lv": _fi_int(fr.get("lv"), 1) or 1,
        "headpic_id": _fi_int(fr.get("headpic_id"), 0),
        "frame_id": _fi_int(fr.get("frame_id"), 0),
        "card_id": _fi_int(fr.get("card_id"), 0),
        "homebg_id": _fi_int(fr.get("homebg_id"), 0),
        "main_mission_info": float(fr.get("main_mission_info") or 0),
        # *_collect_info 是 0..1 的比例字段；无采样比例的行按 计数÷图鉴总数
        # 派生（分母见 GUN_COLLECT_TOTAL 注释），绝不能把计数当比例下发。
        "gun_collect_info": (float(fr["gun_collect_info"])
                             if fr.get("gun_collect_info") is not None
                             else _collect_ratio(fr.get("gun_collect"),
                                                 GUN_COLLECT_TOTAL)),
        "furniture_collect_info": (
            float(fr["furniture_collect_info"])
            if fr.get("furniture_collect_info") is not None
            else _collect_ratio(fr.get("furniture_collect"),
                                FURNITURE_COLLECT_TOTAL)),
        "fairy_collect_info": (float(fr["fairy_collect_info"])
                               if fr.get("fairy_collect_info") is not None
                               else 0.0),
        "intro": str(fr.get("intro") or ""),
        "is_return_user": bool(_fi_int(fr.get("is_return_user"), 0)),
        "medal": medals,
        "medal_with_user": medals_user,
        "medal_is_visible": _fi_int(fr.get("medal_is_visible"), 1),
        "team_info": team_info,
        # 好友自己的 sangvis_info 原始行（SangvisGun ctor 字段）。之前为了
        # 规避 r26 的 KeyNotFound 直接回空数组，导致 3 个有铁血队的好友
        # 名片也看不到铁血队；现在只发 friends.json 的真实行、不再从玩家
        # 池补人，和 teamGuns 的 sangvis_with_friend_available 同源。
        "sangvis_info": _friend_sangvis_info(fr),
        "fairy_info": fairy[1] + fairy[2],
        "dressed": commander["dressed"],
        "commander_emoji": commander["commander_emoji"],
        "gender": _fi_int(fr.get("gender"), 0),
        "vehicle_id": _fi_int(fr.get("vehicle_id"), 0),
    }


def _friend_list_row(d, fr):
    """friends.json 一行 → Friend::.ctor 能读的 Friend/list 行。"""
    fuid = _fi_int(fr.get("uid") or fr.get("f_userid"), 0)
    medals, medals_user = _medal_rows(fr)
    fairy = _friend_fairy_groups(d, fr)
    # Friend/list 行同时被名片页读取：dressed/commander_emoji 与 usercard 同源，
    # 65 个无详情好友只在 commander_info 里有这两项（见 _friend_card_payload）。
    commander = _friend_commander_info(fr)
    row = {
        "f_userid": fuid, "uid": fuid, "user_id": fuid,
        # PC 官方 Friend/list 行带 f_zoneid（字符串，docs/_round17_pc_friend_raw/
        # friend_list_raw_response.json row0）；friends.json 存的是 zone_id。
        "f_zoneid": str(fr.get("zone_id") or fr.get("f_zoneid") or ""),
        "name": str(fr.get("name") or ""),
        "lv": _fi_int(fr.get("lv"), 1) or 1,
        "headpic_id": _fi_int(fr.get("headpic_id"), 0),
        "frame_id": _fi_int(fr.get("frame_id"), 0),
        "homepage_time": _fi_int(fr.get("last_login")
                                 or fr.get("homepage_time"), 0),
        "is_return_user": _fi_int(fr.get("is_return_user"), 0),
        "dorm_id": _fi_int(fr.get("dorm_id"), 0),
        "last_message_time": 0,
        "borrow_team_today": _fi_int(fr.get("borrow_team_today"), 0),
        "last_borrow_team_date": "",
        "give_team_today": 0,
        "last_give_team_date": "",
        # 官方 PC Friend/list 行带好友的到期时间（99/99 与 friends.json 同值，
        # 16 人非 0）；旧实现恒发 0，丢掉这 16 人的真实值。
        "end_time": _fi_int(fr.get("end_time"), 0),
        "notice": "",
        "gun_collect": _fi_int(fr.get("gun_collect"), 0),
        "furniture_collect": _fi_int(fr.get("furniture_collect"), 0),
        "gender": _fi_int(fr.get("gender"), 0),
        "max_dorm": _fi_int(fr.get("max_dorm"), 10) or 10,
        "is_vehicle_visit": _fi_int(fr.get("is_vehicle_visit"), 0),
        # 名片字段（Friend 行同时被名片页/访问页读）
        "card_id": _fi_int(fr.get("card_id"), 0),
        "homebg_id": _fi_int(fr.get("homebg_id"), 0),
        "intro": str(fr.get("intro") or ""),
        "medal": medals,
        "medal_with_user": medals_user,
        "medal_is_visible": _fi_int(fr.get("medal_is_visible"), 1),
        "team_info": _friend_team_info(fr, d),
        # 与 usercard 同源：只回好友自己的 sangvis_info 真实行。
        "sangvis_info": _friend_sangvis_info(fr),
        "fairy_info": fairy[1] + fairy[2],
        "dressed": commander["dressed"],
        "commander_emoji": commander["commander_emoji"],
        "vehicle_id": _fi_int(fr.get("vehicle_id"), 0),
        "detail_known": bool(fr.get("detail_known")),
    }
    ci = fr.get("commander_info")
    if isinstance(ci, dict):
        # 官方行同样带 commander_info（69/99 行采到）；原样透传，
        # 没采到的行保持缺席（与官方采样一致的方差，不造空壳）。
        row["commander_info"] = ci
    # 官方 PC Friend/list 的另一半好友把副官放在**顶层** adjutant（30/99 行，
    # {gun_id,skin,mod,ai}，值为数字字符串；与 commander_info 互斥）。旧实现
    # 只透传 commander_info，这 30 行在列表/名片里两个键都没有。按官方同形
    # 透传：键固定 4 个、值转字符串，缺键保持缺省（不造空壳）。
    adj = fr.get("adjutant")
    if isinstance(adj, dict):
        row["adjutant"] = {
            k: str(adj.get(k)) for k in ("gun_id", "skin", "mod", "ai")
            if adj.get(k) is not None}
    return row


@handler("Friend/list")
def friend_list(uid, req):
    """好友列表（好友界面 + 组队界面 + 名片）。

    响应外层键 = `Data::SaveFriendInfo`(VA 0x21b7e88) 无守卫读取的 `list`；
    每行交给 `Friend::.ctor`。数据 = server/data/friends.json 的 99 个好友
    （PC 客户端 Friend/list 原样顺序），不再把玩家自己当成好友塞进去。
    """
    d = state.load()
    rows = [_friend_list_row(d, fr) for fr in _friends_load()[0]]
    print("[friend] Friend/list 下发 %d 个好友" % len(rows), flush=True)
    return {"list": rows,
            "friend_list": rows, "user_list": rows,
            "apply_list": [], "message_list": [], "random_list": [],
            "prize_list": []}


@handler("Friend/usercard")
def friend_usercard(uid, req):
    """好友名片（RequestUserCardInfo.SuccessJsonHandleData → UserCard::.ctor）。

    请求体 = {"f_userid": <Long>}。自己（社交 id 或登录 uid）走 L1
    user_friend_info 组的名片；其余查 friends.json。查不到的好友按空名片
    （全部根键都在、数值 0/空串）下发，避免客户端取键 NRE。
    """
    fuid = _fi_int(req.get("f_userid") or req.get("user_id")
                   or req.get("uid"), 0)
    print("[friend] Friend/usercard f_userid=%s" % fuid, flush=True)
    return _friend_card_payload(state.load(), fuid, uid)


def _friend_dorm_layout(fuid, room="1"):
    """好友宿舍家具布局（按 uid 确定性生成，复用 5071 家具表）。

    必需两件：204（type=101 地板）与 207（type=301 墙纸）放在 (0,0)，
    否则客户端 LoadDorm 把地板/墙材质置空 → 整间白屏（dorm_spare 同款坑）。
    其余从 5071 的落地家具（type 201/202/203/299）按 uid 抽 12 件，
    坐标落在房间内、互不重叠；同一 uid/房间每次请求结果一致。
    """
    room_i = _fi_int(room, 1) or 1
    rng = random.Random(int(fuid) * 1009 + room_i)
    rows = []
    nid = int(fuid) * 1000 + 1
    for fid in (204, 207):
        rows.append({"id": nid, "dorm": room_i, "x": 0, "y": 0,
                     "furniture_id": int(fid)})
        nid += 1
    pool = [r for r in _furniture_rows()
            if _fi_int(r.get("type"), 0) in (201, 202, 203, 299)]
    picked = rng.sample(pool, min(12, len(pool))) if pool else []
    for i, f in enumerate(picked):
        rows.append({"id": nid, "dorm": room_i,
                     "x": 2 + (i % 5) * 2, "y": 1 + (i // 5) * 2,
                     "furniture_id": _fi_int(f.get("id"), 0)})
        nid += 1
    return rows


def _safe_adjutant_values(d, gun_id, skin, mod):
    """副官 (gun_id, skin, mod)：好友真实值原样保留，只有缺失时才兜底。

    好友的副官是**展示数据**，不要求玩家自己持有该枪：旧实现用
    `_player_gun_pool(d)` 做白名单，把好友 12 个未持有的副官替换成玩家自己的
    副官（如 2495412 的 20065/skin 10203 → 20053/2301），参观页显示错人。
    r17 的对照实验（docs/WORKFLOW_FIX_REPORT_17.md:488-493）已经证明
    `adjutant_list=[]` 也照样 LoadVisitor NRE，副官数值不是 NRE 的成因，所以
    这里不再改写真实值；gun_id<=0（数据里 -1/0 = 无副官）才走玩家兜底。
    """
    gun_id = _fi_int(gun_id, 0)
    if gun_id > 0:
        return gun_id, _fi_int(skin, 0), _fi_int(mod, 0)
    owned = {_fi_int(g.get("gun_id"), 0)
             for g in _player_gun_pool(d)}
    raw = str((d.get("user_record") or {}).get("adjutant") or "")
    parts = [p.strip() for p in raw.split(",")]
    if parts and parts[0].isdigit() and int(parts[0]) > 0:
        return (int(parts[0]), _fi_int(parts[1] if len(parts) > 1 else 0, 0),
                _fi_int(parts[2] if len(parts) > 2 else 0, 0))
    if owned:
        return sorted(owned)[0], 0, 0
    return gun_id, _fi_int(skin, 0), _fi_int(mod, 0)


def _visitor_self_uid(d):
    """LoadVisitor 谓词比较的 UserInfo.userId（本服 uid，默认 9900001）。

    客户端 `<>c::<LoadVisitor>b__128_0` 取 `[Visitor+0x10]+0x18`（Friend.uid）
    与 `[UserRecord 静态块+0x398]+0x20` 比较；运行时后者 = UserInfo.userId
    = 存档 id（缺 id 时的兜底 = gfserver.DEFAULT_UID，gfserver.py:304，
    与 l1.json user_info.id 同源同值，不再本地写死字面量）。
    **不能**用 user_friend_info.f_userid（2184747）：那是社交 id，不是
    LoadVisitor 的匹配键。
    """
    ui = d.get("user_info") or {}
    import gfserver  # 延迟导入：gfserver 顶层 import handlers，顶层互引会循环
    fallback = _fi_int(gfserver.DEFAULT_UID, 0)
    return _fi_int(ui.get("id") or ui.get("user_id"), 0) or fallback


def _friend_adjutant_rows(fr):
    """副官行 + Visitor 匹配键。

    Friend/visit 的 adjutant_list 会被客户端 SuccessJsonHandleData(95014)
    逐行构造 Visitor（0x237bff0 Visitor::.ctor → Friend::.ctor 读
    'f_userid' 写 Friend+0x18），再对 DormConfigData+0x78 的
    currentDormVisitors 调 List<Visitor>.Find。Find 找不到
    Friend.uid == UserInfo.userId 的元素时返回 null，LoadVisitor 在
    0x2bcc5a0 显式 throw NRE。因此每行都必须带本服自己的 uid
    （UserInfo.userId），且行内 commander_info.user_id 同值。
    """
    d = state.load()
    visitor_uid = _visitor_self_uid(d)
    rows = _friend_adjutant_rows_raw(fr)
    for row in rows:
        row["f_userid"] = visitor_uid
        ci = row.get("commander_info")
        if isinstance(ci, dict):
            ci["user_id"] = visitor_uid
    return rows


def _friend_adjutant_rows_raw(fr):
    """好友/自己指挥官的副官行（Visitor::.ctor 的 adjutant 分支）。

    支持枪副官（adjutant）、铁血副官（adjutant_sangvis）、妖精副官
    （adjutant_fairy）；self 的 ci.adjutant 由 _self_commander_info 从
    user_adjutant_multi.single 生成。
    """
    ci = fr.get("commander_info") or {}
    if not isinstance(ci, dict):
        ci = {}
    d = state.load()
    cmd = _friend_commander_info(fr)
    adj = ci.get("adjutant")
    if not adj:
        adj = fr.get("adjutant")
    if isinstance(adj, dict):
        # 30 个好友的副官是官方 Friend/list 顶层 dict（gun_id/skin/mod），
        # 没有 commander_info。旧实现 str(dict) 后按逗号切，第一段是
        # "{'gun_id': 20065" 永远过不了 isdigit()，于是这 30 人全部落到
        # 玩家副官占位（参观页显示成自己的副官）。这里按 dict 直接取。
        gid = _fi_int(adj.get("gun_id"), 0)
        if gid > 0:
            return [{"adjutant": {"gun_id": gid,
                                  "skin": _fi_int(adj.get("skin"), 0),
                                  "mod": _fi_int(adj.get("mod"), 0)},
                     "comment": "", "commander_info": cmd}]
    else:
        parts = [p.strip() for p in str(adj or "").split(",")]
        if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) > 0:
            gid, skin, mod = _safe_adjutant_values(
                d, parts[0], parts[1],
                parts[2] if len(parts) > 2 else 0)
            return [{"adjutant": {"gun_id": gid, "skin": skin, "mod": mod},
                     "comment": "", "commander_info": cmd}]
    raw = str(ci.get("adjutant_sangvis") or "")
    parts = [p.strip() for p in raw.split(",")]
    if parts and parts[0].isdigit():
        return [{"adjutant_sangvis": {"sangvis_id": _fi_int(parts[0], 0)},
                 "comment": "", "commander_info": cmd}]
    raw = str(ci.get("adjutant_fairy") or "")
    parts = [p.strip() for p in raw.split(",")]
    if parts and parts[0].isdigit():
        return [{"adjutant_fairy": {
                    "fairy_id": _fi_int(parts[0], 0),
                    "skin": _fi_int(parts[1] if len(parts) > 1 else 0, 0)},
                 "comment": "", "commander_info": cmd}]
    # 实机 15:24:14 DormController.LoadVisitor NRE：部分好友的
    # commander_info.adjutant 是空串，但 adjutant_multi 里有 single 副官
    # （single|idx|target_type|target_id|skin|...）。没有 visitor 时客户端
    # 会解引用空对象；这里从 adjutant_multi 补第一条有效副官。
    for part in str(ci.get("adjutant_multi") or "").split(","):
        f = part.split("|")
        if len(f) < 5 or f[0] != "single":
            continue
        typ = f[2].strip()
        tid = f[3].strip()
        skin = _fi_int(f[4], 0)
        if not tid.isdigit() or int(tid) <= 0:
            continue
        if typ == "1":
            mod = _fi_int(f[6] if len(f) > 6 else 0, 0)
            gid, skin, mod = _safe_adjutant_values(d, tid, skin, mod)
            return [{"adjutant": {"gun_id": gid, "skin": skin,
                                  "mod": mod},
                     "comment": "", "commander_info": cmd}]
        if typ == "2":
            return [{"adjutant_sangvis": {"sangvis_id": int(tid)},
                     "comment": "", "commander_info": cmd}]
        if typ == "3":
            return [{"adjutant_fairy": {"fairy_id": int(tid),
                                        "skin": skin},
                     "comment": "", "commander_info": cmd}]
    # 33 个好友连 adjutant_multi 都没有：空 adjutant_list 会让
    # DormController.LoadVisitor 在空访客上解引用崩溃（r25 15:24:14）。
    # 用一个**合法**的玩家自己的副官做占位，保证至少 1 个 Visitor。
    multi2 = d.get("user_adjutant_multi") or {}
    for a in (multi2.get("single") if isinstance(multi2, dict) else []) or []:
        if not isinstance(a, dict):
            continue
        if str(a.get("target_type") or "") != "1":
            continue
        gid = _fi_int(a.get("target_id"), 0)
        if gid > 0:
            gid, skin, mod = _safe_adjutant_values(
                d, gid, a.get("skin_id"), a.get("mod"))
            return [{"adjutant": {"gun_id": gid, "skin": skin,
                                  "mod": mod},
                     "comment": "", "commander_info": cmd}]
    gid, skin, mod = _safe_adjutant_values(d, 115, 0, 0)
    return [{"adjutant": {"gun_id": gid, "skin": skin, "mod": mod},
             "comment": "", "commander_info": cmd}]


def _friend_commander_info(fr):
    """Visitor/根 commander_info → CommanderInfo::.ctor 的键。"""
    ci = fr.get("commander_info") or {}
    if not isinstance(ci, dict):
        ci = {}
    presets = {k: str(ci.get(k) or "") for k in
               ("preset1", "preset2", "preset3", "preset4")}
    return {
        "user_id": _fi_int(fr.get("uid") or fr.get("f_userid"), 0),
        "commander_emoji": _fi_int(ci.get("commander_emoji")
                                   or fr.get("commander_emoji"), 0),
        "commander_title": str(ci.get("commander_title") or "0"),
        "dressed": str(ci.get("dressed") or fr.get("dressed") or ""),
        **presets,
    }


def _dorm_furniture_rows(d, room):
    """L1 自己的家具 → Friend/visit 的 furniture_list 行（按房间过滤）。"""
    out = []
    for r in d.get("furniture_with_user_info") or []:
        if not isinstance(r, dict):
            continue
        if str(r.get("dorm")) != str(room):
            continue
        out.append({"id": _fi_int(r.get("id"), 0),
                    "dorm": _fi_int(r.get("dorm"), 0),
                    "x": _fi_int(r.get("x"), -1),
                    "y": _fi_int(r.get("y"), -1),
                    "furniture_id": _fi_int(r.get("furniture_id"), 0)})
    return out


def _friend_visit_payload(d, fuid, req):
    """Friend/visit 响应（RequestVisitOtherDorm.SuccessJsonHandleData）。

    契约（docs/_round17_contracts.md §2）：info 的每个键都无 Contains 守卫，
    必须全给；build_coin_flag 是好友房间的电池显示值（不是独立 battery 键）。

    self 分支（实抓会发自己的社交 id 2184747）：不能再拿确定性假布局，
    家具直接读 L1 furniture_with_user_info（按 dorm_id 过滤），电池显示
    自己的容器可收取值（_bc_collectible），与 Dorm/get_build_coin 同口径。
    """
    fuid = _fi_int(fuid, 0)
    self_visit = _is_self_uid(d, "", fuid)
    if self_visit:
        fr = _self_friend_record(d)
    else:
        fr = _friend_by_uid(fuid) or {}
    room = _req_dorm_room(req) or "1"
    st = _friend_state_read()
    rec = (st.get("friends") or {}).get(str(fuid)) or {}
    # 客户端语义（运行时反汇编 DormUIController::RefreshFriendUI
    # 0x2a3fb10-0x2a3fc04）：btnPrise.SetActive(info.is_praise != 0)，
    # btnLeaveMessage.SetActive(Friend+0x10 == 1 && info.is_praise == 0)。
    # 即 is_praise = 「今天还能点赞」；已点赞的好友要让按钮消失、留言出现。
    # 不能用「已点赞」语义，否则新好友永远不显示点赞按钮（r30 实机现象）。
    is_praise = (not bool(rec.get("praise"))) and not self_visit
    is_battery = bool(rec.get("battery")) and not self_visit
    praise_num = 0 if self_visit else _fi_int(
        (st.get("praise_counts") or {}).get(str(fuid)), 0)
    if self_visit:
        max_dorm = _dorm_room_count(d)
        layout = _dorm_furniture_rows(d, room)
        build_coin_flag = _bc_collectible(d, room)
    else:
        max_dorm = _fi_int(fr.get("max_dorm"), 0) if fr else 0
        layout = _friend_dorm_layout(fuid, room)
        # 电池显示值按自己的 506 余量钳位：满仓时好友房也别亮“可收 N 个”。
        have_bat = _item_num(d, ITEM_BATTERY)
        build_coin_flag = (0 if is_battery else
                           max(0, min(max_dorm, BUILD_COIN_MAX - have_bat)))
    # 展示队/副官统一从 fr 取：self 的 fr.teams = L1 user_friend_info.team_info，
    # 不再是玩家枪池前 6 把（评审修复）。
    gun_rows = [{"gun_id": _fi_int(t.get("gun_id"), 0),
                 "skin": _fi_int(t.get("skin"), 0)}
                for t in (fr.get("teams") or [])
                if isinstance(t, dict)
                and _fi_int(t.get("group_id"), 1) == 1]
    sangvis_rows = [{"sangvis_id": _fi_int(s.get("sangvis_id"), 0)}
                    for s in (fr.get("sangvis_info") or [])
                    if isinstance(s, dict)]
    return {
        "info": {
            "f_userid": fuid,
            "name": str(fr.get("name") or ""),
            "lv": _fi_int(fr.get("lv"), 1) or 1,
            "praise_num": praise_num,
            "is_praise": is_praise,
            "furniture_collect": _fi_int(fr.get("furniture_collect"), 0),
            "gun_collect": _fi_int(fr.get("gun_collect"), 0),
            "is_vehicle_visit": bool(_fi_int(fr.get("is_vehicle_visit"), 0)),
            "headpic_id": _fi_int(fr.get("headpic_id"), 0),
            "homepage_time": _fi_int(fr.get("last_login")
                                     or fr.get("homepage_time"), 0),
        },
        "notice": {"notice": "", "is_view_notice": True},
        "dorm_type": _fi_int(req.get("dorm_type"), 1) or 1,
        "build_coin_flag": build_coin_flag,
        "current_build_coin": _bc_amount(d, room) if self_visit else build_coin_flag,
        "max_dorm": max_dorm,
        "adjutant_list": _friend_adjutant_rows(fr),
        "gun_with_user_list": gun_rows,
        "sangvis_with_user_list": sangvis_rows,
        "furniture_list": layout,
        "commander_info": _friend_commander_info(fr),
        # 多别名：客户端不同版本/页面取哪些键都能拿到值
        "praise_num": praise_num,
        "is_praise": is_praise,
        "furniture_with_user_info": layout,
    }


@handler("Friend/visit")
def friend_visit(uid, req):
    """访问好友宿舍（请求 {"f_userid": <Long>}，可带 dorm_id）。"""
    fuid = _fi_int(req.get("f_userid") or req.get("user_id")
                   or req.get("uid"), 0)
    d = state.load()
    out = _friend_visit_payload(d, fuid, req)
    print("[friend] Friend/visit f_userid=%s 家具=%d 点赞=%s"
          % (fuid, len(out.get("furniture_list") or []),
             out["info"]["is_praise"]), flush=True)
    return out


@handler("Friend/dormGoaway")
def friend_dorm_goaway(uid, req):
    """离开好友宿舍（客户端只发一个离开动作，无响应数据契约）→ 空 ack。"""
    print("[friend] Friend/dormGoaway f_userid=%s"
          % req.get("f_userid"), flush=True)
    return []


# ---------------------------------------------------------------- 每日状态
# 结构：{"day_start": <北京日切 epoch>, "praise_total": n, "battery_total": n,
#        "friends": {"<uid>": {"praise": true, "battery": true}},
#        "praise_counts": {"<uid>": 累计获赞数}}
# 日切只重置当日领取标记/总额；praise_counts 是展示用的累计值，跨日保留。
def _friend_state_normalize(st, now_ts=None):
    """把任意读到的 friend_state → 当日结构（纯函数，读取与审计共用）。

    · 跨日：清当日领取标记/总额，保留累计点赞数 praise_counts；
    · 损坏：friends 里非 dict 的值（如 "202572": 1）直接丢弃，避免
      _friend_claim / _friend_state_flags 的 .get 抛 AttributeError。
    """
    if not isinstance(st, dict):
        st = {}
    today = _bj_day_start(now_ts if now_ts is not None else state.now())
    counts = st.get("praise_counts")
    if not isinstance(counts, dict):
        counts = {}
    if _fi_int(st.get("day_start"), 0) != today:
        return {"day_start": today, "praise_total": 0,
                "battery_total": 0, "friends": {},
                "praise_counts": counts}
    friends = st.get("friends")
    if not isinstance(friends, dict):
        friends = {}
    return {
        "day_start": today,
        "praise_total": _fi_int(st.get("praise_total"), 0),
        "battery_total": _fi_int(st.get("battery_total"), 0),
        "friends": {str(k): v for k, v in friends.items()
                    if isinstance(v, dict)},
        "praise_counts": counts,
    }


def _friend_state_read():
    """读 friend_state.json；跨日保留累计点赞数、清当日状态（不写盘）。"""
    with _friend_lock:
        try:
            with open(FRIEND_STATE_FILE, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        return _friend_state_normalize(st)


def _friend_state_write(st):
    """原子写：同目录 tmp + os.replace。调用方必须持有 _friend_lock。"""
    with _friend_lock:
        os.makedirs(os.path.dirname(FRIEND_STATE_FILE), exist_ok=True)
        tmp = FRIEND_STATE_TMP
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(st, ensure_ascii=False, sort_keys=True))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, FRIEND_STATE_FILE)


def _friend_state_flags(fuid):
    """只读：该好友今天是否已点赞/已收电池 + 累计获赞数。"""
    st = _friend_state_read()
    key = str(_fi_int(fuid, 0))
    rec = (st.get("friends") or {}).get(key) or {}
    return {"praise": bool(rec.get("praise")),
            "battery": bool(rec.get("battery")),
            "praise_total": st.get("praise_total", 0),
            "battery_total": st.get("battery_total", 0),
            "praise_num": _fi_int((st.get("praise_counts") or {}).get(key), 0)}


def _friend_claim(uid, fuid, kind, battery_amount=0):
    """领取一次好友日限（kind = praise / battery）。

    返回 (ok, reason, state, granted)。reason:
      self / unknown / again / daily_limit / cap / empty。
    点赞：+10 道具 508；电池：+min(好友 max_dorm, 9999-持有) 道具 506。
    两项各自「每好友每日 1 次 + 每日总上限 10 次」。

    记账顺序（评审修复）：**先写 friend_state 领取意图，再发道具**。这样
    进程在两步之间崩溃时最多「少发一次」，不会重复发奖；道具写入抛异常则
    在同一临界区回滚刚刚写的领取标记。道具 506 已到 9999 时 paid=0：
    返回 reason='cap'，不写 rec/不递增 total，降耗后当天仍可重试。
    """
    fuid = _fi_int(fuid, 0)
    d = state.load()
    if not fuid or _is_self_uid(d, uid, fuid):
        return False, "self", _friend_state_read(), 0
    # 点赞/电池都必须指向真实好友：过期 uid 不能白拿道具/消耗日限。
    if _friend_by_uid(fuid) is None:
        return False, "unknown", _friend_state_read(), 0
    with _friend_lock:
        st = _friend_state_read()
        rec = st["friends"].setdefault(str(fuid), {})
        if rec.get(kind):
            return False, "again", st, 0
        total_key = kind + "_total"
        if _fi_int(st.get(total_key), 0) >= FRIEND_DAILY_MAX:
            return False, "daily_limit", st, 0

        if kind == "praise":
            granted = FRIEND_PRAISE_REWARD
        else:
            amount = max(0, _fi_int(battery_amount, 0))
            if amount <= 0:
                return False, "empty", st, 0
            have = _item_num(state.load(), ITEM_BATTERY)
            granted = max(0, min(amount, BUILD_COIN_MAX - have))
            if granted <= 0:
                return False, "cap", st, 0

        # ---- 先落领取意图（at-most-once）----
        rec[kind] = True
        st[total_key] = _fi_int(st.get(total_key), 0) + 1
        counts = st.setdefault("praise_counts", {})
        if not isinstance(counts, dict):
            counts = st["praise_counts"] = {}
        if kind == "praise":
            counts[str(fuid)] = _fi_int(counts.get(str(fuid)), 0) + 1
        _friend_state_write(st)
        try:
            if kind == "praise":
                def _grant_praise(dd):
                    state.add_item(dd, ITEM_FRIEND_POINTS,
                                   FRIEND_PRAISE_REWARD)
                    # 任务进度：5188 identity=16「点赞5个其他玩家的宿舍」
                    # （type=like, count=5，官方文案）。Friend/praise 才是宿舍
                    # 点赞；只在 praise 成功发奖分支记（重复/上限/电池分支
                    # 不会走到这里），Gun/like 是图鉴人形点赞，不记。
                    _quest_tick(dd, "like")
                    return FRIEND_PRAISE_REWARD
                state.mutate(_grant_praise,
                             "Friend/praise 好友 %s +%d 道具 %d"
                             % (fuid, FRIEND_PRAISE_REWARD,
                                ITEM_FRIEND_POINTS))
            else:
                def _grant_battery(dd):
                    # 在 state.mutate 内重新读 506：自己宿舍分支不持 friend
                    # 锁，预检与入账之间可能被并发加满（评审 TOCTOU 修复）。
                    have2 = _item_num(dd, ITEM_BATTERY)
                    paid2 = max(0, min(granted, BUILD_COIN_MAX - have2))
                    if paid2:
                        state.add_item(dd, ITEM_BATTERY, paid2)
                    return paid2
                paid2 = state.mutate(_grant_battery,
                                     "好友电池 好友 %s 实得 %d"
                                     % (fuid, granted))
                if paid2 <= 0:
                    # 预检后又被并发加满：回滚领取意图，允许降耗后重试。
                    rec.pop(kind, None)
                    st[total_key] = max(0, _fi_int(st.get(total_key), 0) - 1)
                    _friend_state_write(st)
                    return False, "cap", st, 0
                granted = paid2
        except Exception:
            # 入账失败：回滚意图，避免白扣当日次数。
            rec.pop(kind, None)
            st[total_key] = max(0, _fi_int(st.get(total_key), 0) - 1)
            if kind == "praise":
                counts[str(fuid)] = max(
                    0, _fi_int(counts.get(str(fuid)), 0) - 1)
            _friend_state_write(st)
            raise
        return True, "", st, granted


@handler("Friend/praise")
def friend_praise(uid, req):
    """给好友点赞（RequestNiceDorm.success：package.id + today_praise_num）。

    每好友每日 1 次、总额 10 次；成功 +10 道具 508。重复点/超上限时
    package 为空对象、result=false，客户端仍能拿到 today_praise_num。
    """
    fuid = _fi_int(req.get("f_userid") or req.get("user_id")
                   or req.get("uid"), 0)
    ok, reason, st, granted = _friend_claim(uid, fuid, "praise")
    if ok:
        state.log_note("Friend/praise 好友 %s 成功 +%d 道具 %d（今日 %d/%d）"
                       % (fuid, granted, ITEM_FRIEND_POINTS,
                          st.get("praise_total"), FRIEND_DAILY_MAX))
    else:
        state.log_note("Friend/praise 好友 %s 拒绝 reason=%s（今日 %d/%d）"
                       % (fuid, reason, st.get("praise_total"),
                          FRIEND_DAILY_MAX))
    return {
        "package": {"id": ITEM_FRIEND_POINTS, "num": granted,
                    "type": 1} if ok else {},
        "today_praise_num": _fi_int(st.get("praise_total"), 0),
        "result": ok,
        "is_praise": reason == "again",
        "reason": reason,
        "f_userid": fuid,
        "praise_num": _fi_int(
            (st.get("praise_counts") or {}).get(str(fuid)), 0),
        "friend_points": _item_num(state.load(), ITEM_FRIEND_POINTS),
        "daily_limit": FRIEND_DAILY_MAX,
    }


def _friend_battery_collect(uid, fuid, req):
    """Dorm/get_build_coin 的好友分支（v_user_id != 自己）。

    电池数量 = 对方 max_dorm（每好友每日 1 次、每日总上限 10 次），
    入账道具 506 并按 9999 钳位；**不碰自己的电池容器/最后房间记录**。
    """
    fr = _friend_by_uid(fuid) or {}
    amount = _fi_int(fr.get("max_dorm"), 0)
    if not fr:
        return {"build_coin": 0, "build_coin_max": BUILD_COIN_MAX,
                "remain_coin": 0, "result": False, "reason": "unknown",
                "is_friend": True, "v_user_id": fuid}
    ok, reason, st, paid = _friend_claim(uid, fuid, "battery", amount)
    if ok:
        state.log_note("好友宿舍电池 好友 %s 应得 %d 实得 %d（今日 %d/%d）"
                       % (fuid, amount, paid, st.get("battery_total"),
                          FRIEND_DAILY_MAX))
    return {
        "build_coin": paid if ok else 0,
        "build_coin_max": BUILD_COIN_MAX,
        "remain_coin": 0,
        "friend_battery": amount,
        "is_friend": True,
        "result": ok,
        "reason": reason,
        "v_user_id": fuid,
        "today_battery_num": _fi_int(st.get("battery_total"), 0),
        "daily_limit": FRIEND_DAILY_MAX,
    }


# ---------------------------------------------------------------- 好友列表类端点
@handler("Friend/applylist")
@handler("Friend/messagelist")
@handler("Friend/randomList")
@handler("Friend/teamAndPraisePrize")
@handler("Friend/visitRandom")
def friend_empty_lists(uid, req):
    """好友系统的列表端点（申请/私信/随机推荐/点赞奖励/随机访问）。

    本地移植里没有别人的账号；合法答案就是「空列表」。键名用多别名铺开，
    避免客户端取键 NRE（同 Friend/mall 的坑）。
    """
    return {"friend_list": [], "apply_list": [], "message_list": [],
            "random_list": [], "user_list": [], "prize_list": [],
            "list": [], "search_list": [], "black_list": [],
            "visit_list": []}


@handler("Friend/cosmetic")
def friend_cosmetic(uid, req):
    """好友装扮列表（URL 表 static+0x2xx）。本地移植没有好友装扮 → 空列表。"""
    return {"cosmetic_list": [], "list": [], "user_list": []}


@handler("Friend/search")
def friend_search(uid, req):
    """好友搜索（URL 表 static+0x298）。本地移植没有可搜索的在线账号 → 空结果。"""
    return {"user_list": [], "friend_list": [], "search_list": [],
            "list": [], "count": 0}


@handler("Friend/blackList")
def friend_black_list(uid, req):
    """黑名单列表（static+0x1d0）→ 空列表。"""
    return {"black_list": [], "user_list": [], "list": []}


@handler("Friend/messageget")
def friend_message_get(uid, req):
    """单条私信详情（static+0x248）。没有私信 → 空对象 + 多别名空串。"""
    return {"message": {}, "message_list": [], "id": 0, "content": "",
            "from_user_id": 0, "time": 0, "is_read": True}


@handler("Friend/apply")
@handler("Friend/add")
@handler("Friend/delete")
@handler("Friend/refuse")
@handler("Friend/refuseall")
@handler("Friend/comment")
@handler("Friend/messageadd")
@handler("Friend/messagedel")
@handler("Friend/mallBuy")
def friend_write_ack(uid, req):
    """好友写动作（申请/添加/删除/拒绝/备注/私信/友情点购买）→ 空 ack。

    本地移植只有单账号，这些动作没有可作用的第二个玩家；返回 [] 让客户端
    按「请求已受理」收尾，不再落到 `{"gfserver_unhandled": …}` 诊断载荷。
    """
    print("[friend] 写动作 ack（单机无第二账号）uid=%s" % uid, flush=True)
    return []


_VEHICLE_STRING_KEYS = ("locked_slots", "unlocked_nodes", "skill_id",
                        "component", "common_component", "crew")
_VEHICLE_COMPONENT_STAT_KEYS = (
    "heavy_damage", "light_damage", "reload", "precision", "hit", "armor",
    "dodge", "atk_speed", "crit_rate", "crit_damage", "L_armor_piercing",
    "H_armor_piercing", "def_break", "energy", "energy_bak")


def _vehicle_row(fuid, vehicle_id, src=None):
    """Vehicle::InitFriendVehicle 的**单个载具对象**（0x3b6b91c 的键全给齐）。

    有 src（自己的 vehicle_with_user_info 行）就照抄；好友没有详情时按
    vehicle_id 造一份合法的基础属性（不伪造等级/皮肤）。

    六个 String 子结构必须存在（契约 §3.2）。空串对客户端是安全的：
    InitLockSlot / InitAllUnlockNode 用 String.Split + Int32.TryParse；
    InitTechTreeSkill* 按 ';' 拆后交给 AddTechTreeSkill，它只处理
    "id-lv" 两段（段数 != 2 直接 return）；component/crew 也先按
    ':' '-' 拆并判段数。所以这里无条件写键，缺值写 ""。
    """
    src = src if isinstance(src, dict) else {}
    vid = _fi_int(vehicle_id, 0)
    iid = _fi_int(src.get("id"), 0) or (800000000 + int(fuid) * 10 + vid)
    row = {
        "id": iid, "user_id": _fi_int(fuid, 0), "vehicle_id": vid,
        "life": 4050, "ammo": 6, "mre": 8, "energy": 0, "energy_bak": 0,
        "exp": 0, "basic_effect": 0, "hp": 450, "armor": 0, "dodge": 4,
        "heavy_damage": 60, "light_damage": 45, "reload": 23,
        "atk_speed": 11, "precision": 34, "hit": 8, "crit": 0,
        "crit_dmg": 0, "H_armor_piercing": 20, "L_armor_piercing": 10,
        "def_break": 35, "skin": 0,
    }
    for key in ("life", "ammo", "mre", "energy", "energy_bak", "exp",
                "basic_effect", "hp", "armor", "dodge", "heavy_damage",
                "light_damage", "reload", "atk_speed", "precision", "hit",
                "crit", "crit_dmg", "H_armor_piercing", "L_armor_piercing",
                "def_break", "skin", "vehicle_id"):
        if key in src:
            row[key] = _fi_int(src.get(key), row.get(key, 0))
    for key in _VEHICLE_STRING_KEYS:
        row[key] = str(src.get(key) or "")
    return row


def _stc_dict_rows(name):
    """静态表 → dict 行（容器带 columns 时按列名展开；缺表回 []）。"""
    try:
        table = stc(name)
    except (OSError, ValueError):
        return []
    if isinstance(table, list):
        return [r for r in table if isinstance(r, dict)]
    if not isinstance(table, dict):
        return []
    cols = table.get("columns") or []
    rows = table.get("rows") or []
    if not cols:
        return [r for r in rows if isinstance(r, dict)]
    return [dict(zip(cols, r)) for r in rows if isinstance(r, (list, tuple))]


def _vehicle_ally_template(vehicle_id):
    """5224 StcVehicle_in_ally 的车型模板（没有该车型回 None）。"""
    vid = _fi_int(vehicle_id, 0)
    if not vid:
        return None
    for r in _stc_dict_rows("5224"):
        if _fi_int(r.get("vehicle_id"), 0) == vid:
            return r
    return None


def _vehicle_tech_rows(vehicle_id):
    """5221 StcVehicle_tech_tree 里该车型的全部节点行。"""
    vid = _fi_int(vehicle_id, 0)
    return [r for r in _stc_dict_rows("5221")
            if _fi_int(r.get("vehicle_id"), 0) == vid]


def _vehicle_skill_id(vehicle_id):
    """科技树技能 → '220106-2;220201-2'（AddTechTreeSkill 的 '-' 两段格式）。"""
    vals = [str(r.get("skill_id") or "").strip()
            for r in _vehicle_tech_rows(vehicle_id)]
    return ";".join(v for v in vals if v)


def _vehicle_unlocked_nodes(vehicle_id):
    """科技树节点 id 串（逗号分隔，InitAllUnlockNode 的 Split 格式）。"""
    ids = [_fi_int(r.get("id"), 0) for r in _vehicle_tech_rows(vehicle_id)]
    return ",".join(str(i) for i in ids if i)


def _vehicle_default_id(fuid):
    """好友没采到 vehicle_id 时的默认车型（只取**配置表**车型）。

    旧实现读 L1 vehicle_with_user_info 的第一辆，等于把玩家自己的载具当成
    好友的载具（55 个 is_vehicle_visit=1 但无 vehicle_id 的好友全中）。
    现在候选来自 5215，且必须同时有 5224 同盟模板 / 5221 科技树，
    按 uid 取模稳定选择；不再读玩家存档。
    """
    ids = []
    for r in _stc_dict_rows("5215"):
        vid = _fi_int(r.get("id"), 0)
        if vid and _vehicle_ally_template(vid) and _vehicle_tech_rows(vid):
            ids.append(vid)
    if not ids:
        return 1
    return ids[_fi_int(fuid, 0) % len(ids)]


def _vehicle_crew_refs(spec):
    """'1001:1-190861620,...' → [(slot, type, uid)]；type 1=枪 2=铁血 3=梯队。"""
    out = []
    for chunk in str(spec or "").split(","):
        slot, sep, rest = chunk.partition(":")
        if not sep:
            continue
        typ, sep2, uid = rest.partition("-")
        if not sep2:
            continue
        out.append((_fi_int(slot, 0), _fi_int(typ, 0), _fi_int(uid, 0)))
    return out


def _vehicle_component_refs(spec):
    """'1:168985,2:16174' → [(slot, component_row_id)]。"""
    out = []
    for chunk in str(spec or "").split(","):
        slot, sep, cid = chunk.partition(":")
        if sep:
            out.append((_fi_int(slot, 0), _fi_int(cid, 0)))
    return out


def _vehicle_component_payload(cid, r):
    """VehicleComponent::InitFriendComponent 0x3b6daa8 读的键全给。"""
    out = {
        "id": _fi_int(cid, 0),
        "user_id": _fi_int(r.get("user_id"), 0),
        "component_id": _fi_int(r.get("component_id"), 0),
        "exp": _fi_int(r.get("exp"), 0),
        "level": _fi_int(r.get("level"), 0),
        "is_locked": _fi_int(r.get("is_locked"), 0),
    }
    for i in range(1, 6):
        out["roll_%d" % i] = str(r.get("roll_%d" % i) or "")
    out["unlocked_att"] = str(r.get("unlocked_att") or "")
    for key in _VEHICLE_COMPONENT_STAT_KEYS:
        out[key] = _fi_int(r.get(key), 0)
    out["skill"] = str(r.get("skill") or "")
    return out


def _vehicle_self_objects(d, row):
    """自己的四个 Object：按 L1 载具行的 crew/component 串取真实行。"""
    gun_by = {_fi_int(r.get("id"), 0): r
              for r in (d.get("gun_with_user_info") or [])
              if isinstance(r, dict)}
    sang_by = {_fi_int(r.get("id"), 0): r
               for r in (d.get("sangvis_with_user_info") or [])
               if isinstance(r, dict)}
    squad_src = d.get("squad_with_user_info") or {}
    sq_rows = squad_src.values() if isinstance(squad_src, dict) else squad_src
    squad_by = {_fi_int(r.get("id"), 0): r
                for r in (sq_rows or []) if isinstance(r, dict)}
    comp_src = d.get("vehicle_component_with_user_info") or {}
    cp_rows = comp_src.values() if isinstance(comp_src, dict) else comp_src
    comp_by = {_fi_int(r.get("id"), 0): r
               for r in (cp_rows or []) if isinstance(r, dict)}
    gun_info, sangvis_info, squad_info = [], [], []
    g_seen, s_seen, q_seen = set(), set(), set()
    for _slot, typ, uid in _vehicle_crew_refs(row.get("crew")):
        if not uid:
            continue
        if typ == 1 and uid in gun_by and uid not in g_seen:
            g = gun_by[uid]
            g_seen.add(uid)
            gun_info.append({"id": uid,
                             "gun_id": _fi_int(g.get("gun_id"), 0),
                             "skin": _fi_int(g.get("skin"), 0)})
        elif typ == 2 and uid in sang_by and uid not in s_seen:
            s = sang_by[uid]
            s_seen.add(uid)
            sangvis_info.append({"id": uid,
                                 "sangvis_id": _fi_int(s.get("sangvis_id"), 0),
                                 "skin": _fi_int(s.get("skin"), 0)})
        elif typ == 3 and uid in squad_by and uid not in q_seen:
            q = squad_by[uid]
            q_seen.add(uid)
            squad_info.append({"id": uid,
                               "squad_id": _fi_int(q.get("squad_id"), 0)})
    comp_info, comp_seen = [], set()
    for key in ("component", "common_component"):
        for _slot, cid in _vehicle_component_refs(row.get(key)):
            if not cid or cid in comp_seen or cid not in comp_by:
                continue
            comp_seen.add(cid)
            comp_info.append(_vehicle_component_payload(cid, comp_by[cid]))
    return gun_info, sangvis_info, squad_info, comp_info


def _vehicle_friend_objects(vehicle_id):
    """好友载具的四个 Object：用 5224 的 crew/component 串 join 配置表。

    好友存档没有 gun/sangvis/squad/component 明细，用游戏自带的同盟载具
    模板补：crew 的 id 指向 5004 StcGun_in_ally / 5165 StcSquad_in_ally，
    component 指向 5225 StcVehicle_component_in_ally。id 与字符串必须互相对
    得上，客户端 InitFriendVehicle 才会把车组/部件装上去（r28 之前四个对象
    恒为 {}）。
    """
    tpl = _vehicle_ally_template(vehicle_id) or {}
    gun_by = {_fi_int(r.get("id"), 0): r for r in _stc_dict_rows("5004")}
    squad_by = {_fi_int(r.get("id"), 0): r for r in _stc_dict_rows("5165")}
    comp_by = {_fi_int(r.get("id"), 0): r for r in _stc_dict_rows("5225")}
    gun_info, sangvis_info, squad_info = [], [], []
    g_seen, q_seen = set(), set()
    for _slot, typ, uid in _vehicle_crew_refs(tpl.get("crew")):
        if not uid:
            continue
        if typ == 1 and uid in gun_by and uid not in g_seen:
            g = gun_by[uid]
            g_seen.add(uid)
            gun_info.append({"id": uid,
                             "gun_id": _fi_int(g.get("gun_id"), 0),
                             "skin": _fi_int(g.get("skin"), 0)})
        elif typ == 3 and uid in squad_by and uid not in q_seen:
            q = squad_by[uid]
            q_seen.add(uid)
            squad_info.append({"id": uid,
                               "squad_id": _fi_int(q.get("squad_id"), 0)})
    comp_info, comp_seen = [], set()
    for key in ("component", "common_component"):
        for _slot, cid in _vehicle_component_refs(tpl.get(key)):
            if not cid or cid in comp_seen or cid not in comp_by:
                continue
            comp_seen.add(cid)
            comp_info.append(_vehicle_component_payload(cid, comp_by[cid]))
    return gun_info, sangvis_info, squad_info, comp_info


def _vehicle_self_payload(d, fuid):
    """自己车间：L1 里**当前展示**的载具行（user_friend_info.vehicle_id）。"""
    fi = d.get("user_friend_info") or {}
    want = _fi_int(fi.get("vehicle_id"), 0)
    vmap = d.get("vehicle_with_user_info") or {}
    rows = list(vmap.values()) if isinstance(vmap, dict) else (
        vmap if isinstance(vmap, list) else [])
    rows = [r for r in rows if isinstance(r, dict)]
    row = None
    if want:
        row = next((r for r in rows
                    if _fi_int(r.get("vehicle_id"), 0) == want), None)
    if row is None:
        row = rows[0] if rows else None
    if row is None:
        return {}, [], [], [], []
    vid = _fi_int(row.get("vehicle_id"), 0)
    info = _vehicle_row(fuid, vid, row)
    # locked_slots 在真实存档里就是 ''；skill_id 缺失时按科技树全解锁补。
    if not info.get("skill_id"):
        info["skill_id"] = _vehicle_skill_id(vid)
    if not info.get("unlocked_nodes"):
        info["unlocked_nodes"] = _vehicle_unlocked_nodes(vid)
    guns, sangs, squads, comps = _vehicle_self_objects(d, row)
    return info, guns, sangs, squads, comps


def _vehicle_friend_info(fuid, vehicle_id):
    """好友载具行：数值走 _vehicle_row，六个 String 用 5224/5221 补。"""
    vid = _fi_int(vehicle_id, 0)
    row = _vehicle_row(fuid, vid)
    tpl = _vehicle_ally_template(vid) or {}
    row["locked_slots"] = str(tpl.get("locked_slots") or "")
    row["unlocked_nodes"] = (str(tpl.get("unlocked_nodes") or "")
                             or _vehicle_unlocked_nodes(vid))
    row["skill_id"] = _vehicle_skill_id(vid)
    row["component"] = str(tpl.get("component") or "")
    row["common_component"] = str(tpl.get("common_component") or "")
    row["crew"] = str(tpl.get("crew") or "")
    row["skin"] = _fi_int(tpl.get("skin"), row.get("skin", 0))
    return row


def _vehicle_friend_payload(fuid, fr):
    """好友车间：真实 vehicle_id 优先；没有则用配置表车型稳定兜底。"""
    vid = _fi_int(fr.get("vehicle_id"), 0)
    if not vid and _fi_int(fr.get("is_vehicle_visit"), 0):
        vid = _vehicle_default_id(fuid)
    if not vid:
        return {}, [], [], [], []
    info = _vehicle_friend_info(fuid, vid)
    guns, sangs, squads, comps = _vehicle_friend_objects(vid)
    return info, guns, sangs, squads, comps


def _vehicle_visit_payload(d, fuid, req):
    """Vehicle/visit 响应（RequestVisitOtherVehicleRoom 0x237ce90）。

    顶层键（RequestVisitOtherVehicleRoom.SuccessJsonHandleData 0x237ce90）：
    user_id/user_name/can_maintain/vehicle_info/gun_info/sangvis_info/
    squad_info/vehicle_component_info/vehicle_maintain_num/
    vehicle_maintain_refresh_time/dorm_id/notice。gun_info 等四个 Object
    无 Contains 守卫，必须是 JsonData（数组行有 get_Item(i) 语义，空数组
    get_Count==0 时客户端直接跳过）；**vehicle_info 必须是对象（单个载具行），
    不是数组**——SuccessJsonHandleData 0x237d124 取 `vehicle_info` 后直接
    传给 `Vehicle::InitFriendVehicle`，数组会在 `get_Item("id")` 时
    EnsureDictionary 抛 InvalidOperationException（r25 实机 15:15:23）。

    is_vehicle_visit=1 但 friends.json 没采到 vehicle_id 的 55 个好友：
    按 uid 从**配置表车型**里稳定挑一个（5215 ∩ 5224 ∩ 5221），不再读
    玩家自己的 vehicle_with_user_info（旧实现把玩家的载具当好友的）。

    vehicle_info={} 分支（is_vehicle_visit=0 且无 vehicle_id）也安全：
    客户端 get_Count==0 时置 vehicle=null、跳过整个 InitFriendVehicle
    （0x237d0dc cbz → 0x237d1d0 → 0x237d10c/0x237d110，r30 运行时反汇编），
    不会对空对象取 'id'。

    四个 Object 不再恒为空：自己读 L1 的 gun/sangvis/squad/component 行，
    好友读 5224/5004/5165/5225 同盟模板（详见 _vehicle_self_objects /
    _vehicle_friend_objects）。数组为空时回 []，客户端 get_Count<1 直接跳过。
    """
    fuid = _fi_int(fuid, 0)
    if _is_self_uid(d, "", fuid):
        fr = _self_friend_record(d)
        (vehicle_info, gun_info, sangvis_info,
         squad_info, comp_info) = _vehicle_self_payload(d, fuid)
    else:
        fr = _friend_by_uid(fuid) or {}
        (vehicle_info, gun_info, sangvis_info,
         squad_info, comp_info) = _vehicle_friend_payload(fuid, fr)
    return {
        "user_id": fuid,
        "user_name": str(fr.get("name") or ""),
        "can_maintain": False,
        "vehicle_info": vehicle_info,
        "gun_info": gun_info,
        "sangvis_info": sangvis_info,
        "squad_info": squad_info,
        "vehicle_component_info": comp_info,
        "vehicle_maintain_num": 0,
        "vehicle_maintain_refresh_time": 0,
        # 契约 §3.1 要求 Int；_req_dorm_room 是字符串，必须转回 int。
        "dorm_id": _fi_int(_req_dorm_room(req), 1) or 1,
        "notice": {"notice": "", "is_view_notice": True},
    }


@handler("Vehicle/visit")
def vehicle_visit(uid, req):
    """访问好友机甲（/载具）房间。

    实抓请求体是 `{"to_user_id":2184747}`（requests.log:213044/213046）；
    旧别名链漏了这个键，请求被解析成 fuid=0 → 空载具房。现在
    to_user_id 优先，并兼容 f_userid/user_id/v_user_id/uid/toUserId。
    """
    fuid = _fi_int(req.get("to_user_id") or req.get("toUserId")
                   or req.get("f_userid") or req.get("user_id")
                   or req.get("v_user_id") or req.get("uid"), 0)
    print("[friend] Vehicle/visit f_userid=%s" % fuid, flush=True)
    return _vehicle_visit_payload(state.load(), fuid, req)


@handler("Vehicle/visitInfo")
def vehicle_visit_info(uid, req):
    """车间来访记录（RequestVehicleRoomVisitInfo::SuccessJsonHandleData 0x237841c）。

    客户端读三个根键：is_vehicle_visit(Bool)、last_vehicle_visit_time(Int)、
    vehicle_visit_info(Array)；数组行 VehicleVisitLogItem::.ctor 0x34a5ae0
    读 id / from_user_id / from_user_name / from_user_headpic_id /
    from_user_frame_id / to_user_id / to_user_name / to_user_headpic_id /
    to_user_frame_id / log_time / visit_message（r17 keyscan 复核）。

    实抓 8 次请求体都是 {}（requests.log:213601/214101/214585/215145 等）
    → 查自己车间；单账号本地移植没有第二个玩家来访，空数组是合法结果
    （客户端 get_Count<1 直接跳过，0x2378610）。旧实现与 Vehicle/visit 共用
    handler，返回的是 Vehicle/visit 的 12 键，这三个根键全部缺失。
    """
    d = state.load()
    fuid = _fi_int(req.get("to_user_id") or req.get("toUserId")
                   or req.get("f_userid") or req.get("user_id"), 0)
    if not fuid:
        fuid = _self_friend_uid(d)
    if _is_self_uid(d, uid, fuid):
        fr = _self_friend_record(d)
    else:
        fr = _friend_by_uid(fuid) or {}
    return {
        "is_vehicle_visit": bool(_fi_int(fr.get("is_vehicle_visit"), 0)),
        "last_vehicle_visit_time": 0,
        "vehicle_visit_info": [],
    }


# ================================================================ Dorm 族 11 条补齐（2026-11-19）
#
# 与上两段（「路由覆盖补齐」「Gun 族 12 条补齐」）同理：集中追加在文件末尾，避免
# 与并行工作流在文件上部（格纳库/制造/任务）的编辑冲突，后续整理再按模块搬迁。
#
# 信封判据（与上段一致，来自运行时 dump 反汇编实证的规律）：
#   SuccessHandleData      → WWW::get_text → ConnectionController::CheckONE
#                            （只认明文 "[]"/"1"）→ handler 必须 return []
#                            且路由名登记 gfserver.PLAIN_ACK_ROUTES
#   SuccessJsonHandleData  → JsonWWWResultHandler → '#'+gzip 加密 JSON 信封
#
# 本轮（2026-11-19）实跑过的取证命令，各 handler 的 docstring 引用其输出：
#   python tools/findmethod.py <Name> --all      # midx / meta / VA
#   python tools/clsfields.py --exact <Class>    # 请求类字段序
#   python tools/keyscan.py <meta> --all         # 响应键扫描（空输出 = 方法体密文）
#   GF_META=memfix python tools/lit_slot.py --scan <meta>
#   python tools/re2_dis.py <VA> <n>             # 按 VA 反汇编方法体
#   grep -n <route> tools/_simrecon_requrls_map.out
#
# 注意：本段**不**修改 gfserver.py；明文 ack 路由由脚本统一接进
# PLAIN_ACK_ROUTES（见本批 ImplResult.plainAcks）。
DORM_NOTICE_KEY = "dorm_notice_info"
DORM_GUIDE_FINISH_KEY = "dorm_guide_finish_info"


def _dorm_analysis_req(req):
    """Dorm/data_analysis* 的请求字段（slot/input_level/number/quick/costNum）。

    键名口径 = **字段名即 JSON 键**（同 Dorm/skinToGun 对 RequestSendGift.Request
    的注释，handlers.py:33403-33406）。字段来自本轮实跑
    `python tools/clsfields.py --exact RequestSquadDataAnalysisBegin` →
    `slot, input_level, number, quick, listPrice, …`（listPrice 是本地价，不发）；
    Finish 类只发 `slot, quick`，FinishPart 只发 `quick, costNum`，缺键按 0。
    解析结果**只进日志**（响应键无证据，见各 handler），不参与任何落账。
    """
    out = {}
    for k in ("slot", "input_level", "number", "quick", "costNum"):
        v = req.get(k)
        if v in (None, ""):
            out[k] = 0
            continue
        try:
            out[k] = int(v)
        except (TypeError, ValueError):
            out[k] = 0
    return out


def _dorm_datacell_accrue(d, now):
    """把情报中心「整周期产量」折进枢纽缓冲（**不取走、不产 gain**）。

    与 Dorm/get_data_cell（handlers.py:27566-27641）的结算模型同构，只做前半段：
        have   = min(暂存上限, 缓冲 + 产量 × floor((now-ts)/周期))
        缓冲   = have
        时钟   = base + cycles×周期（保留相位）
    并把 user_record.last_datacell_change_time 镜像成 item14 的时钟（客户端画
    「450/450」条读 UserRecord+0x44，handlers.py:27630-27639）。
    **不推进** base<=0 的旧档/首见行：收取端点把它当「枢纽已满」且不起表
    （handlers.py:27601-27602），本批端点的结算语义未实证，不凭空起表。
    容器 surplus_datacell_info 缺失时直接回 {} 且不动 L1（建容器是收取端点的事）。
    返回 {"14": 缓冲余量, "15": 缓冲余量}；cfg 读不到回 {}。
    """
    try:
        (iid_r, per_r, cap_r, _sr), (iid_p, per_p, cap_p, _sp), unit = \
            _datacell_cfg(d)
    except (TypeError, ValueError):
        return {}
    buf = d.get("surplus_datacell_info")
    if not isinstance(buf, dict):
        return {}
    by_id = {str(it.get("item_id")): it
             for it in d.get("item_with_user_info") or []}
    out, touched = {}, False
    for iid, per, cap, bkey in ((iid_r, per_r, cap_r, "base"),
                                (iid_p, per_p, cap_p, "senior")):
        row = by_id.get(str(iid))
        if row is None:
            continue
        try:
            base = int(row.get("last_recover_time") or 0)
        except (TypeError, ValueError):
            base = 0
        if base <= 0:
            continue                       # 旧档/首见：不起表（见 docstring）
        cycles = max(0, (now - base) // unit)
        try:
            cached = int(buf.get(bkey) or 0)
        except (TypeError, ValueError):
            cached = 0
        have = min(cap, cached + cycles * per)
        buf[bkey] = have
        row["last_recover_time"] = str(base + cycles * unit)
        out[str(iid)] = have
        touched = touched or cycles > 0
    if touched:
        ts = _datacell_clock(d)
        if ts is not None and ts > 0:
            d.setdefault("user_record", {})["last_datacell_change_time"] = str(ts)
    return out


def _dorm_analysis_settle(note):
    """Dorm/data_analysis 与 _finish 共用的结算入口。

    `state.mutate`（state.py:85-91）**无条件** save（重写整份 L1），所以先
    state.load() 探测：枢纽缓冲容器 surplus_datacell_info 不是 dict 时直接回 {}，
    连 mutate 都不进（不产生任何写盘）。这是本批端点「不落账」口径的落实点。
    """
    try:
        probe = state.load()
    except (OSError, ValueError):
        return {}
    if not isinstance(probe.get("surplus_datacell_info"), dict):
        return {}
    return state.mutate(lambda d: _dorm_datacell_accrue(d, state.now()), note)


def _dorm_fur_free_pair(d):
    """当前**未占用**的 (家具实例 id, 静态家具 id)。

    与 dorm_skin_to_gun 的 `_fur_reject`（handlers.py:33442-33478）同口径：
    客户端把响应里的 (dorm_with_user_id, furniture_id) 当新家具 Add 进按实例 id
    建键的 tBaseDatas，返回已存在的实例 id 会抛「数据中存在重复id！」并中断
    SuccessJsonHandleData（crashlog.txt:13958-13966）；静态 id 取玩家第一件已有
    家具（101 兜底），绝不回 0（Furniture::get_info(0) → NRE，
    crashlog.txt:13657-13670）。失败档不落盘，所以实例 id 只能是 max(id)+1。
    """
    ids, static_fid = [], 101
    rows = d.get("furniture_with_user_info") or []
    if isinstance(rows, list):
        for r in rows:
            try:
                ids.append(int(r.get("id") or 0))
            except (TypeError, ValueError):
                pass
            try:
                fid = int(r.get("furniture_id") or 0)
            except (TypeError, ValueError):
                fid = 0
            if fid > 0 and static_fid == 101:
                static_fid = fid
    try:
        ids.append(int(d.get("furniture_id_seq") or 0))
    except (TypeError, ValueError):
        pass
    return (max(ids) + 1 if ids else 0), static_fid


def _dorm_fur_fail():
    """失败档响应：带一对合法且未占用的家具键（口径同 dorm_skin_to_gun 的
    `_fur_reject`，handlers.py:33442-33478）。不落盘。"""
    try:
        cur = state.load()
    except (OSError, ValueError):
        cur = {}
    nid, fid = _dorm_fur_free_pair(cur)
    return {"status": 0, "dorm_with_user_id": nid, "furniture_id": fid}


def _dorm_fur_alloc(d, poster):
    """成功档：新分配一个家具实例（收纳库，dorm=0 / x,y=-1）并刷新图鉴，
    返回 (实例 id, 静态家具 id)。

    逐行同构 dorm_skin_to_gun 的持久化段（handlers.py:33527-33550）：实例 id
    必须**每次新发**（复用已存在实例 id 会让客户端抛「数据中存在重复id！」）；
    静态 id 取 5087.poster（_gift_poster_furniture 已保证落在 5015 表内），
    poster 无效（礼物 201-214 共 14 行）时退回玩家第一件已有家具的静态 id。
    """
    rows = d.get("furniture_with_user_info")
    if not isinstance(rows, list):
        rows = []
        d["furniture_with_user_info"] = rows
    static_fid = poster
    if static_fid <= 0:
        static_fid = 101
        for r in rows:
            try:
                fid = int(r.get("furniture_id") or 0)
            except (TypeError, ValueError):
                fid = 0
            if fid > 0:
                static_fid = fid
                break
    ids = []
    for r in rows:
        try:
            ids.append(int(r.get("id") or 0))
        except (TypeError, ValueError):
            pass
    try:
        ids.append(int(d.get("furniture_id_seq") or 0))
    except (TypeError, ValueError):
        pass
    next_id = (max(ids) + 1) if ids else 1
    rows.append({"id": str(next_id), "dorm": "0", "x": -1, "y": -1,
                 "furniture_id": str(static_fid)})
    d["furniture_id_seq"] = next_id
    _refresh_dorm_meta(d)
    return next_id, static_fid


@handler("Dorm/data_analysis")
def dorm_data_analysis(uid, req):
    """数据分析开始（Begin）。**信封 = 标准 JSON（'#'+gzip）**。

    请求键：slot / input_level / number / quick
      （`python tools/clsfields.py --exact RequestSquadDataAnalysisBegin` 本轮实跑 →
      `F: slot, input_level, number, quick, listPrice, …`；listPrice 是本地价格不发；
      键名口径见 handlers.py:33403-33406）。
    响应键：**无**（requiredKeys 为空）——
      `python tools/keyscan.py 110242 --all` 只输出
      `== method 110242 va=0x293f7b0 size=0x138`（无键名），
      `GF_META=memfix python tools/lit_slot.py --scan 110242` 只输出
      `relocs in usage range: 249088`；方法体在磁盘上是密文，re2_dis 反出 0 条
      指令 → 不编造键，回 {}（LitJson 缺键 get_Item 得 null / get_Int 得 0，
      见 handlers.py:33418-33419 的实证）。
    证据来源：`python tools/findmethod.py SquadDataAnalysis --all` →
    RequestSquadDataAnalysisBegin.{Request midx=110241 / SuccessJsonHandleData
    midx=110242}，方法名以 SuccessJsonHandleData 结尾 ⇒ 按项目定案判据走 JSON 信封。
    结算：按同模块 Dorm/get_data_cell（handlers.py:27555）的模型把情报中心整周期
    产量折进枢纽缓冲（_dorm_datacell_accrue：**不取走、不产 gain**）；不调
    _refresh_dorm_meta —— 本端点不碰家具。
    契约未实证处：Begin 是否真的与情报中心同一结算、响应是否被读取，实机验证后
    再定形。
    """
    p = _dorm_analysis_req(req)
    _dorm_analysis_settle("Dorm/data_analysis slot=%s lv=%s n=%s quick=%s"
                          % (p["slot"], p["input_level"], p["number"],
                             p["quick"]))
    return {}


@handler("Dorm/data_analysis_complete")
def dorm_data_analysis_complete(uid, req):
    """数据分析（分批）完成。**信封 = 标准 JSON**；**最小安全骨架**。

    confidence=low：只有「命名对应」，无 URL 绑定实证。
    请求键：quick / costNum（`python tools/clsfields.py --exact
      RequestSquadDataAnalysisFinishPart` 本轮实跑 → `F: quick, costNum,
      listPrice, …`；listPrice 本地不发）。解析后只进日志，不参与落账。
    响应键：**无**。关键负面证据（本轮实跑）：
      `python tools/keyscan.py 110254 --all` → `== method 110254
      va=0x29416d0 size=0x8`（8 字节，无键名）；
      `python tools/re2_dis.py 0x29416d0 6` → 只有一条无意义指令
      （`ldff1w {z3.d}, p4/z, …`）⇒ SuccessJsonHandleData 是空存根，客户端这条
      分支很可能被裁掉、没有真实入口。
    证据来源：`python tools/findmethod.py SquadDataAnalysis --all` →
    RequestSquadDataAnalysisFinishPart.{Request midx=110253 / SuccessJsonHandleData
    midx=110254}；`tools/_simrecon_requrls_map.out:6` 有
    'Dorm/data_analysis_complete' 字符串记录，但无法证明它就是 FinishPart 发的。
    契约未实证，实机验证后再定形：回结构合法的 {}，**不落盘、不扣费、不发奖**。
    """
    p = _dorm_analysis_req(req)
    state.log_note("Dorm/data_analysis_complete quick=%s costNum=%s"
                   "（无入口实证，空实现）" % (p["quick"], p["costNum"]))
    return {}


@handler("Dorm/data_analysis_finish")
def dorm_data_analysis_finish(uid, req):
    """数据分析完成（Finish）。**信封 = 标准 JSON（'#'+gzip）**。

    请求键：slot / quick（`python tools/clsfields.py --exact
      RequestSquadDataAnalysisFinish` 本轮实跑 → `F: slot, quick, listPrice, …`；
      listPrice 本地不发）。
    响应键：**无**（requiredKeys 为空）——`python tools/keyscan.py 110245 --all`
      本轮实跑 → `== method 110245 va=0x293fd38 size=0x144c`（无键名）；
      `GF_META=memfix python tools/lit_slot.py --scan 110245` 无键输出；VA
      0x293fd38 在磁盘上密文 → 回 {}，不编造键。
    证据来源：`python tools/findmethod.py SquadDataAnalysis --all` →
    RequestSquadDataAnalysisFinish.{Request midx=110244 / SuccessJsonHandleData
    midx=110245}，方法名以 SuccessJsonHandleData 结尾 ⇒ 标准 JSON 信封。
    结算：与 Dorm/data_analysis 共用 _dorm_datacell_accrue（口径同
    Dorm/get_data_cell，handlers.py:27566-27641），**不取走**、不产 gain。
    契约未实证处同 Begin：实机验证后再定形。
    """
    p = _dorm_analysis_req(req)
    _dorm_analysis_settle("Dorm/data_analysis_finish slot=%s quick=%s"
                          % (p["slot"], p["quick"]))
    return {}


@handler("Dorm/data_analysis_finish_all")
def dorm_data_analysis_finish_all(uid, req):
    """数据分析「全部完成」。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：`python tools/findmethod.py SquadDataAnalysis --all` 本轮实跑 →
    `RequestSquadDataAnalysisFinishAll.{Request midx=110247 /
    **SuccessHandleData** midx=110248}` —— 方法名**不带 Json**，按项目已定案判据
    （SuccessHandleData → WWW::get_text → ConnectionController::CheckONE，只认
    解密结果 "[]"，见 handlers.py:5869-5872）⇒ 必须 return [] 且登记
    gfserver.PLAIN_ACK_ROUTES（本文件不改 gfserver.py，由脚本统一接线）。
    请求键：**无**（`python tools/clsfields.py --exact
    RequestSquadDataAnalysisFinishAll` 本轮实跑 → 只有 `listPrice` 与 Hotfix 槽）。
    响应键：**无**（明文 ack 无响应体）。
    同族明文 ack 先例：Dorm/changeSkin（handlers.py:27429-27431）、Dorm/share
    （handlers.py:27410-27413）、Dorm/skinRead（server/gfserver.py:975）。
    """
    return []


@handler("Dorm/getDrawEvent")
def dorm_get_draw_event(uid, req):
    """抽奖活动数据（DrawEvent）。**信封 = 标准 JSON（'#'+gzip）**。

    请求键：missiongroupid（`python tools/clsfields.py --exact RequestDrawEvent`
      本轮实跑 → `F: missiongroupid, jsonData, …`；小写命名符合「字段名即 JSON
      键」口径，jsonData 是本地容器不发）。
    响应键：**无**（requiredKeys 为空）——`python tools/keyscan.py 109472 --all`
      本轮实跑 → `== method 109472 va=0x1c67ca0 size=0x8`；
      `python tools/re2_dis.py 0x1c67ca0 6` → `add x0, x0, #0x10` /
      `b #0x35a74c0` 等跳板（目标 0x35a74c0 是编译器生成的 async 状态机，本轮
      未追键名）⇒ 回 {}，不编造键。
    证据来源：`python tools/findmethod.py RequestDrawEvent --all` →
    RequestDrawEvent.{Request midx=109471 / SuccessJsonHandleData midx=109472}。
    **风险**：`tools/_simrecon_requrls_map.out:145`（static+0x490）只证明字符串
    存在，与 RequestDrawEvent 的绑定未实证；若实机发现客户端对根做 foreach
    （需要数组），改回 []。
    """
    return {}


@handler("Dorm/openRed")
def dorm_open_red(uid, req):
    """宿舍红包（开）。**信封 = 标准 JSON**；**最小安全骨架**（取证失败）。

    取证（本轮实跑，全部为空）：
      · `python tools/findmethod.py OpenRed` → `# hits=0`；
      · 契约给出：遍历 metadata 全类型名（正则 openred|sharered|redpacket|
        hongbao|packet）无任何 Request* 类命中（本轮未复跑该遍历，按契约材料引用）；
      · L1 顶层键按 'red' 扫描无命中（本轮以 .tmp/acc/l1.json 实跑）；
      · 唯一记录：`tools/_simrecon_requrls_map.out:166` static+0x538
        slot=0x7979478 'Dorm/openRed'。
    请求键 / 响应键：均无证据（requiredKeys 为空）。
    契约未实证，实机验证后再定形：回结构合法的 {}，**不落盘、不发奖**。
    若实现后发现客户端走 CheckONE（SuccessHandleData），须改明文 [] 并登记
    PLAIN_ACK_ROUTES。
    """
    return {}


@handler("Dorm/receiveSangvisFavor")
def dorm_receive_sangvis_favor(uid, req):
    """宿舍点击收铁血好感（与 Dorm/receive_favor 成对）。**信封 = 标准 JSON**。

    同族实证（confidence=high）：
      · dorm_receive_favor（handlers.py:36840-36871）的 docstring 明写「宿舍点击
        收好感（与 Dorm/receiveSangvisFavor 成对）」；增量 =
        game_config favor_click（2500，server/data/stc/game_config_info.json 本轮
        实跑确认存在该 parameter_name） × can_click，收完置 can_click="0"，
        封顶走 _favor_add（handlers.py:31361，favor_toplimit）。
      · 查行方式仿 dorm_gift_to_sangvis（handlers.py:33677-33683）：遍历
        sangvis_with_user_info 按 id 找行（L1 实测 122 行，行内确有 can_click 键）。
    请求键：**未实抓**（receive_favor 自身注释也承认「请求体未实抓，id 从三处取」），
      故按 sangvis_with_user_id / sangvis_id / gun_id 三键兜底。
    响应键：按同族形状给 {"status": 1/0}（Dorm/receive_favor、Dorm/giftToGun 同形）
      + add_favor / all_favorup_sangvis（Dorm/giftToSangvis 的形状，
      handlers.py:33717-33720）——DormController::SettleDormFavor 按**绝对** favor
      刷新（见 Dorm/change 注释 handlers.py:1126-1135）。本会话无该方法反汇编
      证据，故 requiredKeys 仍为空。
    """
    key = str(req.get("sangvis_with_user_id") or req.get("sangvis_id")
              or req.get("gun_id") or "")
    add = _game_config_int("favor_click", 2500)

    def apply(d):
        row = None
        for s in d.get("sangvis_with_user_info") or []:
            if str(s.get("id")) == key:
                row = s
                break
        if row is None:
            return None
        try:
            clicks = int(row.get("can_click") or 0)
        except (TypeError, ValueError):
            clicks = 0
        if clicks <= 0:
            return None
        _favor_add(row, add * clicks)
        row["can_click"] = "0"
        # 任务进度：5188 identity=20「收集5颗爱心」（type=heart_collect,
        # count=5，官方文案「收集5颗爱心」）；按实际收取的 can_click 次数记，
        # clicks<=0 的失败早退不计。
        _quest_tick(d, "heart_collect", n=clicks)
        try:
            favor_now = int(row.get("favor") or 0)
        except (TypeError, ValueError):
            favor_now = 0
        return {"add": add * clicks, "favor": favor_now}

    out = state.mutate(apply, "Dorm/receiveSangvisFavor sv=%s" % key)
    if out is None:
        return {"status": 0}
    state.log_note("Dorm/receiveSangvisFavor sv=%s favor+%d"
                   % (key, int(out.get("add") or 0)))
    try:
        sv_id = int(key)
    except (TypeError, ValueError):
        sv_id = 0
    return {"status": 1,
            "add_favor": int(out.get("add") or 0),
            "all_favorup_sangvis": [{"sangvis_with_user_id": sv_id,
                                     "favor_afteradd": int(out.get("favor") or 0)}]}


@handler("Dorm/set_notice")
def dorm_set_notice(uid, req):
    """宿舍留言/看板设置。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源（confidence=high）：
      · `python tools/findmethod.py SetDormNotice --all` 本轮实跑 →
        RequestSetDormNotice.{Request midx=110159 / **SuccessHandleData**
        midx=110160} —— 方法名**不带 Json** ⇒ 明文 ack（CheckONE 只认 "[]"），
        必须 return [] 且登记 gfserver.PLAIN_ACK_ROUTES（脚本统一接线）。
      · 请求键：`python tools/clsfields.py --exact RequestSetDormNotice` 本轮实跑 →
        `F: notice, openNotice, is_show_commander, is_use_commander, …`。
      · 强交叉证据：Friend/dormInfo 的响应就发
        `"notice": {"is_view_notice": "1", "notice": ""}` 与
        is_show_commander / is_use_commander（handlers.py:1040-1042），四个键名与
        类字段精确对应。
      · 明文 ack 先例：Dorm/changeSkin（handlers.py:27429-27431）、Dorm/share
        （handlers.py:27410-27413）。
    响应键：无（明文 ack 无响应体）。
    落账：契约 reuse 指定「写 user_record/dorm 行的 notice 字段」，故主落点是
    `user_record.dorm`（L1 实测 user_record 下无 dorm 键，本轮按需新建；值直接
    取请求原文，不编造）。同时镜像进 L1 顶层自用块 dorm_notice_info 作留档。
    注意：客户端**当前不读**这两块——Friend/dormInfo 仍硬编码
    notice / is_show_commander / is_use_commander（handlers.py:1040-1042），
    本批未接线（Friend/ 模块不在本 ask 范围），见 ImplResult.open。
    """
    def apply(d):
        info = d.get(DORM_NOTICE_KEY)
        if not isinstance(info, dict):
            info = d[DORM_NOTICE_KEY] = {}
        info["user_id"] = str(state.ui(d).get("id") or "")
        rec = d.setdefault("user_record", {})
        dorm_row = rec.get("dorm")
        if not isinstance(dorm_row, dict):
            dorm_row = rec["dorm"] = {}
        for k in ("notice", "openNotice", "is_show_commander",
                  "is_use_commander"):
            if k in req:
                val = str(req.get(k))
                info[k] = val
                dorm_row[k] = val
        return len(info)

    state.mutate(apply, "Dorm/set_notice")
    return []


@handler("Dorm/shareRed")
def dorm_share_red(uid, req):
    """分享红包。**信封 = 标准 JSON**；**最小安全骨架**（取证失败）。

    取证（本轮实跑）：`python tools/findmethod.py ShareRed` → `# hits=0`。
    唯一疑似类 RequestShareReward（`python tools/findmethod.py ShareReward --all`
    本轮实跑 → Request midx=110186 / SuccessJsonHandleData midx=110187；
    `python tools/clsfields.py --exact RequestShareReward` → 零业务字段）只是命名
    相近（「分享奖励」vs「分享红包」），**无绑定实证**。
    唯一记录：`tools/_simrecon_requrls_map.out:146` 'Dorm/shareRed'。
    请求键 / 响应键：均无证据（requiredKeys 为空）。
    契约未实证，实机验证后再定形：回结构合法的 {}，**不落盘、不发奖**。
    若后续证实它就是 RequestShareReward，JSON 判据成立可保持空壳；若证实走
    SuccessHandleData，须改明文 [] 并登记 PLAIN_ACK_ROUTES。
    """
    return {}


@handler("Dorm/skinToNpc")
def dorm_skin_to_npc(uid, req):
    """给 NPC 送装扮礼物（RequestSendGiftToNpc）。**信封 = 标准 JSON**。

    证据来源：`python tools/findmethod.py SendGiftToNpc --all` 本轮实跑 →
    RequestSendGiftToNpc.{Request midx=110146 / SuccessJsonHandleData midx=110147 /
    <SuccessJsonHandleData>b__5_0 midx=110148}；方法名以 SuccessJsonHandleData
    结尾 ⇒ 标准 JSON 信封。路由字符串见
    `tools/_simrecon_requrls_map.out:278`。
    请求键：`python tools/clsfields.py --exact RequestSendGiftToNpc` 本轮实跑 →
    `F: gift, mChangeSkinRepeat, isNewSkin, …`（后两个是响应回填的本地态，不发）；
    **实际 JSON 键名未实抓**（对比同族 Dorm/skinToGun 的实抓三键
    item_id/gun_with_user_id/num，handlers.py:33403-33406），故按
    item_id / npc_id / num 多键兜底，并支持 gift 本身是
    {"item_id","npc_id","num"} 对象（字段名 gift 是容器）。
    响应键：`python tools/keyscan.py 110147 --all` 无键名输出、
    `python tools/re2_dis.py 0x35657ec 16` 只反出 CanvasGroup::set_alpha 的存根 ⇒
    requiredKeys 留空，键名按同族形状给。
    主体仿 dorm_skin_to_gun（handlers.py:33402）：5087 装扮礼物（skin 列>0）才受理
    → 先扣 gift_with_user_info 库存（不足/缺行 → 零改动）→ 未拥有 add_skin、
    已拥有黑卡本体 +1（INDEX_SKIN_CONTRACT §7.3）→ 按 5087.poster 发海报家具实例。
    **所有**返回（含失败档）都带合法的 (dorm_with_user_id, furniture_id)：同族
    RequestSendGift.SuccessJsonHandleData(0x2629434) 缺键按 0 解析 →
    Furniture::get_info(0) NRE 白屏（crashlog.txt:13657-13670），本端点若复用同一
    响应解析必须同样带这两个键（handlers.py:33411-33425）。
    未做：NPC 好感 —— L1 顶层键与 server/data/stc 都没有 npc 表（本轮实跑：L1
    无 npc* 键），npc_id 无法校验，故只落礼物/皮肤/海报，不写任何 npc 好感。
    """
    gift = req.get("gift")
    src = dict(req)
    if isinstance(gift, dict):
        # gift 是对象时以对象内的键为准，请求顶层键兜底（键名未实抓）
        for k, v in gift.items():
            src.setdefault(k, v)

    def _pick(*names):
        for n in names:
            v = src.get(n)
            if v not in (None, ""):
                return v
        return None

    try:
        item_id = int(_pick("item_id", "gift_id") or 0)
        raw_num = _pick("num", "number")
        num = 1 if raw_num in (None, "") else int(raw_num)
    except (TypeError, ValueError):
        return _dorm_fur_fail()
    if num < 1:
        return _dorm_fur_fail()
    npc_key = str(_pick("npc_id", "npc_with_user_id", "id") or "")
    if _gift_favor(item_id) is None:
        return _dorm_fur_fail()          # 5087 无该行：不白送、不扣货
    skin = _gift_skin(item_id)
    if not skin:
        return _dorm_fur_fail()          # 非装扮礼物：客户端本应走 giftToGun
    poster = _gift_poster_furniture(item_id)
    meta = {"id": 0, "fid": 0}

    def apply(d):
        if not _gift_consume(d, item_id, num):
            return None
        skins = d.get("skin_with_user_info")
        if isinstance(skins, dict) and str(skin) in skins:
            state.add_item(d, ITEM_SKIN_EXCHANGE, 1)
            _sync_blackcard_mirror(d)
        else:
            state.add_skin(d, skin)
        nid, fid = _dorm_fur_alloc(d, poster)
        meta["id"], meta["fid"] = nid, fid
        return {"skin": skin}

    out = state.mutate(apply, "Dorm/skinToNpc npc=%s item=%d num=%d skin=%d"
                       % (npc_key, item_id, num, skin))
    if out is None:
        return _dorm_fur_fail()
    d = state.load()
    return {"gift_with_user_info": d.get("gift_with_user_info", []),
            "item_with_user_info": d.get("item_with_user_info", []),
            "skin_with_user_info": d.get("skin_with_user_info", {}),
            "user_info": state.ui(d),
            "dorm_with_user_id": int(meta["id"]),
            "furniture_id": int(meta["fid"])}


@handler("Dorm/squadGuideFinish")
def dorm_squad_guide_finish(uid, req):
    """编队引导奖励领取。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：`python tools/findmethod.py GuideFinishPrize --all` 本轮实跑 →
    RequestGuideFinishPrize.{Request midx=109797 / **SuccessHandleData**
    midx=109798} —— 方法名**不带 Json** ⇒ 明文 ack（CheckONE 只认 "[]"），必须
    return [] 且登记 gfserver.PLAIN_ACK_ROUTES（脚本统一接线）。
    请求键：drawEventId（`python tools/clsfields.py --exact
    RequestGuideFinishPrize` 本轮实跑 → 唯一业务字段）。
    响应键：无（明文 ack 无响应体）。
    风险：类名 GuideFinish* 与路由 squadGuideFinish 语义相近，但 URL 绑定未实证
    （`tools/_simrecon_requrls_map.out:503` 只有字符串记录）；同族旁证
    RequestMissionGuide 只有 Request、没有 Success* 方法（`python tools/
    findmethod.py MissionGuide --all` 仅 2 条），已排除。
    落账：把 drawEventId 记进 L1 自用块 dorm_guide_finish_info（去重；客户端不读
    该块，响应无体）。引导进度本身的形状参照 Index/guide 的 guide_info
    （handlers.py:37099-37136），但本端点没有 guide 串可写，故只记领取痕迹。
    """
    raw = req.get("drawEventId")
    eid = str(raw) if raw not in (None, "") else ""

    def apply(d):
        info = d.get(DORM_GUIDE_FINISH_KEY)
        if not isinstance(info, dict):
            info = d[DORM_GUIDE_FINISH_KEY] = {}
        info["user_id"] = str(state.ui(d).get("id") or "")
        got = info.get("draw_event_ids")
        if not isinstance(got, list):
            got = info["draw_event_ids"] = []
        if eid and eid not in got:
            got.append(eid)
        return len(got)

    state.mutate(apply, "Dorm/squadGuideFinish drawEventId=%s" % eid)
    return []


def _skin_rows():
    """皮肤表（StcSkin / 5048：id, name, extra, fit_gun, ai, voice, is_hidden...）。"""
    return stc("skin")


def _blackcard_skins():
    """黑卡商城的固定编号顺序：5048 里 **skin_source==3**、非隐藏的皮肤。

    契约（INDEX_SKIN_CONTRACT §5.2/§6.3）：
      · 渠道由 5048 col15 skin_source 决定：1=商城、2=采购、3=黑卡、4=无法获得；
        旧实现只取 id<1000 且 out[:60]，60 条里只有 29 条真是 source3，
        未拥有的 403 条 source3 皮肤里有 374 条没下发 → 皮肤页没有黑卡渠道。
      · 不再按 id 过滤、不再截断；同一 skin id 只保留一行（5048 id 唯一）。
    客户端按 GashaPrize.item_type == 2 认皮肤，item_id = 皮肤 id（须 <99999，
    get_isSkin 0x348a004 的阈值）。
    """
    try:
        rows = _skin_rows()
    except Exception:
        return []
    out, seen = [], set()
    for r in rows:
        sid = int(r["id"])
        if int(r.get("skin_source") or 0) != 3:
            continue
        if int(r.get("is_hidden") or 0) == 1:
            continue
        if sid in seen:
            continue
        seen.add(sid)
        out.append(sid)
    return out


@handler("Dorm/black_exchange_list")
def dorm_black_exchange_list(uid, req):
    """黑卡商城在售清单。

    客户端 RequestBlackCardList.SuccessJsonHandleData 把响应当**字典**：
    清空 GashaPrize 列表后遍历 json.Keys，把每个 value（数组）里的行
    逐个 new GashaPrize(row) 塞进去 —— 行 schema 与 reward_list 完全一致
    （id/item_id/item_type/pool/exchange_cost/is_exchange/
     blackcard_exchange_cost/is_blackcard_exchange）。键本身只当分组用。
    """
    state.mutate(_ensure_blackcard, "Dorm/black_exchange_list")
    return {BLACKCARD_POOL: _blackcard_prizes()}


@handler("Dorm/black_exchange")
def dorm_black_exchange(uid, req):
    """黑卡兑换：扣黑卡碎片换家具。

    请求体 = {"id": <prize.id>}（RequestExchangeBlackCard.Request
    0x2b14fcc 的 WritePropertyName 字面量槽 0x7b19470，memfix 解出 "id"；
    写的值是 [request+0x38] 奖品行 +0x10 的 id），
    这里按 prize_id/item_id/id 兼容取，另保留「第一个整数值」兜底。
    响应只被读一个键：dorm_with_user_id（新家具实例 id；皮肤分支 0 合法）。
    扣费口径 = blackcard_exchange_cost 张卡 × 10 片/张。
    """
    want = None
    for key in ("prize_id", "prizeId", "id", "item_id", "itemId"):
        v = req.get(key)
        if isinstance(v, (int, str)) and str(v).lstrip("-").isdigit():
            want = int(v)
            break
    if want is None:
        for v in req.values():
            if isinstance(v, int) or (isinstance(v, str) and v.lstrip("-").isdigit()):
                want = int(v)
                break
    # 黑卡行的 id 有两套：客户端黑卡页读的是 **Dorm/gasha.reward_list** 那份
    # （_gasha_pools 给黑卡行重新编号成全局 pid），Dorm/black_exchange_list
    # 用的是 _blackcard_stock 自己的 1..N。客户端实际只加载前者，所以请求里
    # 的 prize id 很可能落在全局 pid 上；两套都查，且行 id 优先于 item_id，
    # 避免「家具 item_id == 某皮肤行 id」时把皮肤兑换发成家具。
    # 已拥有行也要参与 id 匹配，否则旧 id 可能落入另一件商品的 item_id 兜底。
    pool_rows = [p for p in _gasha_pools(include_owned_blackcard=True)[1]
                 if str(p.get("pool")) == BLACKCARD_POOL]
    local_rows = _blackcard_stock(include_owned=True)
    prize = None
    for rows in (pool_rows, local_rows):
        for p in rows:
            if int(p["id"]) == want:
                prize = p
                break
        if prize is not None:
            break
    if prize is None:
        for rows in (pool_rows, local_rows):
            for p in rows:
                if int(p["item_id"]) == want:
                    prize = p
                    break
            if prize is not None:
                break
    if prize is None:
        return {"dorm_with_user_id": 0}

    need = int(prize.get("blackcard_exchange_cost") or 1)
    spent = [0, 0]

    def pay(d):
        pieces, cards = spent
        if pieces:
            state.add_item(d, ITEM_BLACKCARD_PIECE, -pieces)
        if cards:
            state.add_item(d, ITEM_SKIN_EXCHANGE, -cards)
    acted = [""]      # apply 内记录实际动作，供 mutate 后写准确的日志

    def apply(d):
        # Use complete groups of ten first. Never break a whole card to make change.
        groups = min(need, max(0, _item_num(d, ITEM_BLACKCARD_PIECE)) // BLACKCARD_PIECE_PER_CARD)
        spent[:] = [groups * BLACKCARD_PIECE_PER_CARD, need - groups]
        if _item_num(d, ITEM_SKIN_EXCHANGE) < spent[1]:
            return None
        # 响应口径（二进制复核 2026-10-31）：RequestExchangeBlackCard
        # ::SuccessJsonHandleData(0x2b15164) 只读一个键 dorm_with_user_id
        # （0x2b15208 get_Item + 0x2b15224 get_Int → this+0x44；字面量槽
        # 0x7b283e0="dorm_with_user_id"），缺键/0 都合法、不 NRE。皮肤分支
        # 的刷新走客户端本地：GashaponController/skin 页的 reward handler
        # （0x349b5bc 读 request+0x40 成功标志、0x2fe6afc 读本地 prize 行
        # item_type@+0x18==2 → item_id@+0x14 查 Gift::GetGift），与响应形状
        # 无关 —— 所以皮肤分支回 {"dorm_with_user_id": 0} 就是客户端要的
        # 对象形状，不要再包别的键（INDEX_SKIN_CONTRACT §6.5 的
        # item_type=2 响应对象说法已被推翻）。
        if int(prize["item_type"]) == 2:            # 换装货架 → 发皮肤
            skins = d.setdefault("skin_with_user_info", {})
            if skins == []:  # 新档空集合可为数组，只转换空数组
                skins = d["skin_with_user_info"] = {}
            sid = str(prize["item_id"])
            if sid in skins:
                # U17：同一皮肤重复兑换不重复扣片。客户端黑卡页的兑换判定
                # 是本地账（pieces/10 与本地 prize 行），已拥有的皮肤在重新
                # 拉取 Dorm/gasha 前仍留在列表里、允许再次点兑换（请求体只
                # 是 {"id":<prize.id>}，0x2b14fcc），这里幂等返回 0、不扣片。
                acted[0] = "repeat-skin"
                return 0
            pay(d)
            # 同一 mutate 内同步 user_info.blackCardPieces 镜像：客户端黑卡页读
            # UserInfo.get_blackCardPieces()（INDEX_SKIN_CONTRACT §6.4），不同步
            # 会让顶栏仍显示兑换前的碎片数（2026-10-29 实机 item54=150 而镜像
            # 仍 180），必须重登经 settle_blackcard_mirror_now 才恢复。
            _sync_blackcard_mirror(d)
            skins[sid] = {"skin_id": sid, "user_id": str(uid), "is_read": "0"}
            acted[0] = "skin"
            return 0
        pay(d)
        _sync_blackcard_mirror(d)
        rows = d.setdefault("furniture_with_user_info", [])
        next_id = max([int(r.get("id") or 0) for r in rows]
                      + [int(d.get("furniture_id_seq") or 0)]) + 1
        rows.append({"id": str(next_id), "dorm": "0", "x": -1, "y": -1,
                     "furniture_id": str(prize["item_id"])})
        d["furniture_id_seq"] = next_id
        _refresh_dorm_meta(d)
        acted[0] = "furniture"
        return next_id

    res = state.mutate(apply, "Dorm/black_exchange prize=%s" % want)
    if res is None:
        return {"dorm_with_user_id": 0}
    if acted[0] == "repeat-skin":
        state.log_note("Dorm/black_exchange 皮肤 %s 已拥有，重复兑换不扣片（幂等）"
                       % prize["item_id"])
    elif acted[0]:
        state.log_note("Dorm/black_exchange 黑卡换%s prize=%s item=%s 扣 %d 片及 %d 张"
                       % ("皮肤" if acted[0] == "skin" else "家具",
                          want, prize["item_id"], spent[0], spent[1]))
    return {"dorm_with_user_id": res}


@handler("Dorm/composeBlackCard")
def dorm_compose_blackcard(uid, req):
    """黑卡合成：碎片（道具 54）合成黑卡（道具 43）。

    请求体是空对象（RequestComposeBlackCard.Request 只写 {}），由服务端决定
    合多少；响应只读 compose_num（SuccessHandleData 拿它本地 AddItem(54, -n*10)
    + AddItem(43, +n)，n 就是这次合出来的**张数**）。
    这里按「有多少合多少」：n = 碎片数 // 10。
    """
    def apply(d):
        n = _item_num(d, ITEM_BLACKCARD_PIECE) // BLACKCARD_PIECE_PER_CARD
        if n <= 0:
            return 0
        state.add_item(d, ITEM_BLACKCARD_PIECE, -n * BLACKCARD_PIECE_PER_CARD)
        state.add_item(d, ITEM_SKIN_EXCHANGE, n)
        # 同一 mutate 内同步黑卡镜像（碎片 -n*10、黑卡 +n），避免顶栏/兑换页
        # 用到旧值；与 Dorm/black_exchange 同口径。
        _sync_blackcard_mirror(d)
        return n

    n = state.mutate(apply, "Dorm/composeBlackCard")
    if n:
        state.log_note("Dorm/composeBlackCard 合成黑卡 ×%d" % n)
    return {"compose_num": n or 0}


@handler("Dorm/decompose")
def dorm_decompose(uid, req):
    """家具分解：把收纳库里的家具拆成礼物（decompose_gift）。"""
    ids = None
    for key in ("furniture_list", "ids", "list", "furniture"):
        v = req.get(key)
        if isinstance(v, list):
            ids = [str(x.get("id") if isinstance(x, dict) else x) for x in v]
            break
    if ids is None and req.get("id"):
        ids = [str(req["id"])]
    if not ids:
        return []

    def apply(d):
        keep, drop = [], []
        fur = _furniture_by_id()
        for r in d.get("furniture_with_user_info") or []:
            (drop if str(r.get("id")) in ids else keep).append(r)
        if not drop:
            return None
        for r in drop:
            f = fur.get(int(r.get("furniture_id") or 0))
            gift = int(f.get("decompose_gift") or 0) if f else 0
            if gift:
                state.add_item(d, gift, 1)
        d["furniture_with_user_info"] = keep
        _refresh_dorm_meta(d)
        return len(drop)

    n = state.mutate(apply, "Dorm/decompose")
    if n:
        state.log_note("Dorm/decompose 分解 %d 件家具" % n)
    return []


@handler("Dorm/skinRead")
def dorm_skin_read(uid, req):
    """笔记薄「观看回忆」的 ack。实抓（requests.log:131046）：

      {"user_id":"9900001","skin_group_id":6,"skin_id":808}

    **响应必须是明文 ack `[]`**（已挂 PLAIN_ACK_ROUTES），理由同
    Sangvis/teamSangvis：未注册时回 `#`+gzip 兜底 → 弹「程序运行错误！
    请重新登录！」（实机 s60_mem.png），且 crashlog 无 LitJson 异常；
    同族 Dorm/changeSkin、Dorm/share 也都是明文 ack。
    副作用：把该皮肤标为已读（skin_with_user_info[skin_id].is_read = "1"，
    该表既有行就是 {skin_id,user_id,is_read}），客户端下次据此不再提示。
    """
    try:
        sid = str(int(req.get("skin_id") or 0))
    except (TypeError, ValueError):
        sid = ""

    def apply(d):
        if not sid or sid == "0":
            return 0
        skins = d.get("skin_with_user_info")
        if not isinstance(skins, dict):
            return 0
        row = skins.get(sid)
        if not isinstance(row, dict) or str(row.get("is_read")) == "1":
            return 0
        row["is_read"] = "1"
        return 1

    n = state.mutate(apply, "Dorm/skinRead skin=%s" % sid)
    if n:
        state.log_note("Dorm/skinRead skin=%s -> is_read=1" % sid)
    return []


