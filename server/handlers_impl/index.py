"""handlers.py Index 聚合层原文搬运（源：server/handlers.py「载具实例键归一（Index/index）」1911-1970、「GFTool 骨架（2026-11-16 拍板）」12236-12618、「制造状态对账（Index/index 登录结算）」13203-14145（含 13886 资料室「编撰作战报告」子段）、「自己的名片设置」29658-29736、「M31 剩余端点收口」31023-31157、「预设与纪录（2026-10-24，实抓+反汇编定案）」34919-35213、「路由覆盖补齐」37240-37805、「Index 族 28 条补齐（2026-11-19）」39300-40134；区间内混入的「Gun 族 12 条补齐」已归 sangvis.py、「Dorm 族 11 条补齐」已归 social.py、「Targettrain 族 7 条补齐」已归 battle_settle.py、「Commander 族 7 条」暂无归属，均未搬留在原处；跨域引用符号按总规则上提 .common，factory/train 已搬符号直接 import）。"""
import hashlib
import json
import os
import random
import re

import state
from .common import _rb_tick

from .common import _gun_max_hp
from .common import l1, stc, handler, _arg_int, _game_config_int, _save_mails, mails_content, _client_mails, _gun_row_by_id, _career_int, _fi_int, BASE, _stc_zip_rows, _item_num, _merge_package, _package, _grant_package, _quest_period_ends, _quest_ensure_period, _quest_tick, _bj_day_start


# ------------------------------------------------- 载具实例键归一（Index/index）
# L1 的 vehicle_with_user_info 是**唯一**键 != 行 id 的 *_with_user_info 字典：
# 官方导入时把键写成了 vehicle_id（"1"/"2"），行里 id 却是实例 id（72/3643）。
# 客户端 UserInfo 按 JSON 对象键建字典，部署时 `DeploymentVehicleTeamController
# ::Init`(0x2532718) 用 spot_act_info 里的 vehicle_with_user_id（实例 id，
# 2026-10-30 11:53 实抓 vehicle_spots=[{"vehicle_with_user_id":3643}]）去查
# 该字典；键是 1/2 → 查不到 → VehicleTeam 构造返回 null →
# `NullReferenceException ... DeploymentVehicleTeamController.Init ←
# DeploymentController.RequestStartMissionHandle`（crashlog 11:53:04），
# 载具战斗停在回合 00。这里按行 id 重键（幂等）；其余 *_with_user_info 都是
# 键==id，口径一致。
VEHICLE_INFO_KEY = "vehicle_with_user_info"


def _vehicle_info_rekey(d):
    rows = d.get(VEHICLE_INFO_KEY)
    if not isinstance(rows, dict) or not rows:
        return 0
    out, moved = {}, 0
    for k, row in rows.items():
        if isinstance(row, dict) and row.get("id") not in (None, ""):
            nk = str(row.get("id"))
            if nk != str(k):
                moved += 1
            if nk in out and nk != str(k):
                # 目标键已被另一行占用：保留旧键，宁可不动也不丢行。
                out[str(k)] = row
            else:
                out[nk] = row
        else:
            out[str(k)] = row
    if moved:
        d[VEHICLE_INFO_KEY] = out
    return moved


def _vehicle_info_due(d):
    rows = d.get(VEHICLE_INFO_KEY)
    if not isinstance(rows, dict):
        return False
    for k, row in rows.items():
        if isinstance(row, dict) and row.get("id") not in (None, "") \
                and str(row.get("id")) != str(k):
            return True
    return False


def settle_vehicle_info(d):
    _vehicle_info_rekey(d)
    return 1


def settle_vehicle_info_now():
    """没差异就不写盘（与其它 settle_*_now 同口径）。"""
    if not _vehicle_info_due(state.load()):
        return 0
    return state.mutate(settle_vehicle_info,
                        "settleVehicleInfo: 载具实例键按 id 归一")


# ------------------------------------------------- GFTool 骨架（2026-11-16 拍板）
# 用户口径：三条链（普通人形 / 重型人形 / 装备）的骨架以社区模拟器 GFTool
# 为准（iop.js，sha256 9d6f5244…de5ea），星级概率换成用户自定义表（非官方）。
#
# 枪种编号：iop.js 用 HG=1 SMG=2 AR=3 RF=4 MG=5 SG=6；5005 的 col9 是
# HG=1 SMG=2 **RF=3 AR=4** MG=5 SG=6（AR/RF 互换）。已用枪名核对：
#   id 65 "HK416" → col9=4（iop 里是 AR=3）；id 48 "WA2000" → col9=3
#   （iop 里是 RF=4）。所以代码内部一律用 GFTool 口径（与下面门槛/乘数表
#   同口径），只在筛 5005 行时用 GUN_TYPE_TO_COL9 换算，否则 HG/AR/RF 的
#   门槛会套到错误枪种上。
GUN_TYPE_TO_COL9 = {1: 1, 2: 2, 3: 4, 4: 3, 5: 5, 6: 6}
GUN_COL9_TO_TYPE = dict((v, k) for k, v in GUN_TYPE_TO_COL9.items())

# 人形普通建造星级（按四项总和，降序查档）。**自定义，非官方**：官方公示
# 平均 3/10/27/60，用户要求「适当提高一些，没必要定这么死」，故中低档比
# 官方略提。每档权重和 = 1.0，直接用标准轮盘（不再走 _pick_rank 的
# 「余量归最高星」逻辑）。
GUN_STAR_TIERS = (
    (3000, {5: 0.10, 4: 0.21, 3: 0.33, 2: 0.36}),
    (2000, {5: 0.08, 4: 0.18, 3: 0.32, 2: 0.42}),
    (1200, {5: 0.06, 4: 0.15, 3: 0.30, 2: 0.49}),
    (420, {5: 0.04, 4: 0.12, 3: 0.28, 2: 0.56}),
    (200, {5: 0.02, 4: 0.08, 3: 0.25, 2: 0.65}),
    (0, {5: 0.01, 4: 0.07, 3: 0.22, 2: 0.70}),
)

# 重型人形星级档（客户端可选三档）。**自定义，非官方**（官方 15/45/40、
# 20/60/20、25/75/0）。
HEAVY_STAR_TIERS = {
    1: {5: 0.18, 4: 0.47, 3: 0.35},
    2: {5: 0.23, 4: 0.57, 3: 0.20},
    3: {5: 0.30, 4: 0.70, 3: 0.00},
}
# 档位来源已解（2026-11-17 反汇编定案）：请求里的 input_level 就是
# FactoryResourceController._currentLevel，1..3 是 special_develop_input
# （game_config "1:3,20:5,50:10"）的 1-based 条目下标 —— 档 1/2/3 = 3/5/10
# 个契约·核心。上界由 UpdateSPLevelButtonStatus 用 level == list.Count 关掉
# 加号按钮锁死为 3。取证见 tools/dis_one.py 79003/79007/79016/79044 与
# docs/re2/factory_research.md:637-671。input_level==0（普通 type!=2 分支
# get_currentLevel 返回 wzr）归一到 1 档。
HEAVY_STAR_TIER_USED = 1


def _heavy_tier_from_level(level):
    """input_level(1..3 特殊投入档下标) → HEAVY_STAR_TIERS 键。

    0/None/负数（普通批量建造）退回 HEAVY_STAR_TIER_USED，>3 钳到 3
    （客户端上界 = special_develop_input 条数 = 3）。
    """
    try:
        lv = int(level)
    except (TypeError, ValueError):
        return HEAVY_STAR_TIER_USED
    if lv < 1:
        return HEAVY_STAR_TIER_USED
    return min(lv, 3)


# 装备星级（按四项总和，降序查档）。**自定义，非官方**：官方平均
# 6.5/15/30/48.5。重型/特殊同用这张表（池里 5★ 25 件，远超 5 件门槛）。
EQUIP_STAR_TIERS = (
    (2000, {5: 0.14, 4: 0.25, 3: 0.33, 2: 0.28}),
    (1200, {5: 0.11, 4: 0.21, 3: 0.32, 2: 0.36}),
    (580, {5: 0.08, 4: 0.17, 3: 0.30, 2: 0.45}),
    (360, {5: 0.05, 4: 0.13, 3: 0.27, 2: 0.55}),
    (0, {5: 0.03, 4: 0.10, 3: 0.17, 2: 0.70}),
)

# 枪种进池门槛（iop.js makeTdoll 的 if 条件，普通池口径）。签名统一为
# (mp, ammo, mre, part, total)，键用 GFTool 枪种号。
# type6(SG) 普通池恒 False：SG 只在重型出现（5005 obtain=1 里本来也没有
# SG 行，双重保险）。
GUN_GATES = {
    1: lambda mp, ammo, mre, part, total: total <= 920,
    2: lambda mp, ammo, mre, part, total: True,
    3: lambda mp, ammo, mre, part, total: total >= 800,
    4: lambda mp, ammo, mre, part, total: mp >= 300 and mre >= 300,
    5: lambda mp, ammo, mre, part, total: (mp >= 400 and ammo >= 600
                                          and part >= 300),
    6: lambda mp, ammo, mre, part, total: False,
}
# 重型池门槛（iop.js makeTdoll_Heavy 的 if 条件，:690-837）：SG 用 ENV 给的
# 门槛；SMG/AR 恒进；RF 要 4141（人力/口粮各 4000）；MG 要 4614（人力
# 4000、弹药 6000、零件 4000）。重型池没有 HG（5005 obtain=2 无 type1 行）。
GUN_GATES_HEAVY = {
    1: lambda mp, ammo, mre, part, total: False,
    2: lambda mp, ammo, mre, part, total: True,
    3: lambda mp, ammo, mre, part, total: True,
    4: lambda mp, ammo, mre, part, total: mp >= 4000 and mre >= 4000,
    5: lambda mp, ammo, mre, part, total: (mp >= 4000 and ammo >= 6000
                                          and part >= 4000),
    6: lambda mp, ammo, mre, part, total: (mp >= 4000 and ammo >= 1000
                                          and mre >= 6000 and part >= 3000),
}


def _mul_hg(mp, ammo, mre, part, total):
    """iop.js getMul_HG（:487）：820-919→0.37、420-819→1、220-419→0.7、其余 0.37。"""
    if 820 <= total < 920:
        return 0.37
    if 420 <= total < 820:
        return 1.0
    if 220 <= total < 420:
        return 0.7
    return 0.37


def _mul_smg(mp, ammo, mre, part, total):
    """iop.js getMul_SMG（:499）：≥1800→0.9、1000-1799→1、600-999→0.6、其余 0.3。"""
    if total >= 1800:
        return 0.9
    if total >= 1000:
        return 1.0
    if total >= 600:
        return 0.6
    return 0.3


def _mul_ar(mp, ammo, mre, part, total):
    """iop.js getMul_AR（:511）：≥1000→1 否则 0.8；再 ammo<400 ×0.9、mre<400 ×0.9。"""
    m = 1.0 if total >= 1000 else 0.8
    if ammo < 400:
        m *= 0.9
    if mre < 400:
        m *= 0.9
    return m


def _mul_rf(mp, ammo, mre, part, total):
    """iop.js getMul_RF（:525）：≥1100→1、800-1099→0.7、其余 0.5；
    再 mp<400 ×0.8、mre<400 ×0.8。"""
    if total >= 1100:
        m = 1.0
    elif total >= 800:
        m = 0.7
    else:
        m = 0.5
    if mp < 400:
        m *= 0.8
    if mre < 400:
        m *= 0.8
    return m


def _mul_mg(mp, ammo, mre, part, total):
    """iop.js getMul_MG（:541）：≥1700→1 否则 0.8。"""
    return 1.0 if total >= 1700 else 0.8


def _mul_sg(mp, ammo, mre, part, total):
    """iop.js getMul_SG（:549）：≥18000→1、17000-17999→0.8、其余 0.6；
    再 ammo≤3000 ×1、3000<ammo≤5000 ×0.9、其余 ×0.8。

    注意 iop.js 的 SG 块有 bug：它调 getMul_SG 算完 mul_sg，但列表项却是用
    creatTdollInfo_SMG 压进去的，实际乘的是 SMG 乘数。这里按正确语义实现
    ——SG 用自己的乘数。
    """
    if total >= 18000:
        m = 1.0
    elif total >= 17000:
        m = 0.8
    else:
        m = 0.6
    if ammo <= 3000:
        return m
    if ammo <= 5000:
        return m * 0.9
    return m * 0.8


def _mul_smg_h(mp, ammo, mre, part, total):
    """iop.js getMul_SMG_H（:566）：基数 3，按资源段递减。"""
    if total >= 22000:
        return 3 * 0.2
    if total >= 18000:
        return 3 * 0.4
    if total >= 10000:
        return 3 * 0.6
    if total >= 7000:
        return 3 * 0.8
    return 3.0


def _mul_ar_h(mp, ammo, mre, part, total):
    """iop.js getMul_AR_H（:581）：基数 3，按资源段递减。"""
    if total >= 22000:
        return 3 * 0.15
    if total >= 18000:
        return 3 * 0.2
    if total >= 15000:
        return 3 * 0.3
    if total >= 12000:
        return 3 * 0.4
    if total >= 10000:
        return 3 * 0.6
    if total >= 7000:
        return 3 * 0.8
    return 3.0


def _mul_rf_h(mp, ammo, mre, part, total):
    """iop.js getMul_RF_H（:600）：基数 3，按资源段递减。"""
    if total >= 22000:
        return 3 * 0.25
    if total >= 18000:
        return 3 * 0.35
    if total >= 14000:
        return 3 * 0.5
    if total >= 12000:
        return 3 * 0.7
    return 3.0


def _mul_mg_h(mp, ammo, mre, part, total):
    """iop.js getMul_MG_H（:615）：基数 3，17000-17999 是满值段，其余递减。"""
    if total >= 22000:
        return 3 * 0.4
    if total >= 20000:
        return 3 * 0.6
    if total >= 18000:
        return 3 * 0.8
    if total >= 17000:
        return 3.0
    return 3 * 0.8


# 枪种乘数（乘在个体权重上；分值是模拟器作者的拟合，不是官方）。
GUN_TYPE_MUL = {1: _mul_hg, 2: _mul_smg, 3: _mul_ar,
                4: _mul_rf, 5: _mul_mg, 6: _mul_sg}
GUN_TYPE_MUL_H = {1: _mul_hg, 2: _mul_smg_h, 3: _mul_ar_h,
                  4: _mul_rf_h, 5: _mul_mg_h, 6: _mul_sg}

# GFTool 个体权重表（tools/iop_weights.json，按 5005 id 索引）。两个候选：
#   · 本地仓库：BASE=…/gfserver/server → …/gfserver/tools/iop_weights.json；
#   · 设备部署：BASE=…/files/gfserver（handlers.py 同级）→ 先试
#     …/files/tools/，再试 …/files/gfserver/tools/。
# 都不在时走中位数兜底，不抛（不会让制造整单失败）。
_IOP_WEIGHTS_CANDIDATES = (
    os.path.join(os.path.dirname(BASE), "tools", "iop_weights.json"),
    os.path.join(BASE, "tools", "iop_weights.json"),
)
_IOP_WEIGHTS = {"loaded": False, "guns": {}, "med": {}}


def _median(vals):
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0


def _iop_weights():
    """iop_weights.json → {5005_id: (GFTool 枪种, 个体权重 w, 星)}（模块级缓存）。

    按 _IOP_WEIGHTS_CANDIDATES 顺序找第一个存在的文件。缺文件/坏 JSON 不抛，
    返回空 dict（调用侧全部走中位数/100 兜底）。具名键（'HK416'、'汤姆森'
    一类，112 个）无法映射成 5005 id，直接跳过。
    """
    if _IOP_WEIGHTS["loaded"]:
        return _IOP_WEIGHTS["guns"]
    guns = {}
    used = ""
    for path in _IOP_WEIGHTS_CANDIDATES:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            raw = data.get("guns") if isinstance(data, dict) else None
            for k, v in (raw or {}).items():
                try:
                    gid = int(k)
                    gtype = int(v.get("type") or 0)
                    w = float(v.get("w") or 0)
                    star = int(v.get("star") or 0)
                except (TypeError, ValueError, AttributeError):
                    continue
                if gid > 0 and w > 0:
                    guns[gid] = (gtype, w, star)
            used = path
            break
        except (OSError, ValueError) as exc:
            print("[develop] iop_weights 解析失败（%s）：%s"
                  % (path, exc), flush=True)
    if not used:
        print("[develop] iop_weights 缺失（试过 %s）-> 全部走中位数兜底"
              % (list(_IOP_WEIGHTS_CANDIDATES),), flush=True)
    by_rt, by_r = {}, {}
    for gtype, w, star in guns.values():
        by_rt.setdefault((star, gtype), []).append(w)
        by_r.setdefault(star, []).append(w)
    med = {}
    for key, vals in by_rt.items():
        m = _median(vals)
        if m:
            med[key] = m
    for key, vals in by_r.items():
        m = _median(vals)
        if m:
            med[("r", key)] = m
    _IOP_WEIGHTS["guns"] = guns
    _IOP_WEIGHTS["med"] = med
    _IOP_WEIGHTS["loaded"] = True
    print("[develop] iop_weights 载入 %d 个 id（%s）"
          % (len(guns), used or "-"), flush=True)
    return guns


def _iop_gun_weight(gun_id, rank, gtype):
    """个体权重：命中用 iop w；否则同 (星, 枪种) 中位数 → 同星中位数 → 100。"""
    try:
        rec = _iop_weights().get(int(gun_id))
    except (TypeError, ValueError):
        rec = None
    if rec and rec[1] > 0:
        return float(rec[1])
    med = _IOP_WEIGHTS.get("med") or {}
    for key in ((rank, gtype), ("r", rank)):
        v = med.get(key)
        if v:
            return float(v)
    return 100.0


def _wheel(weights):
    """标准加权轮盘（权重和不必为 1）；空表/全 0 → 0。"""
    total = 0.0
    for w in weights.values():
        if w and w > 0:
            total += w
    if total <= 0:
        return 0
    x = random.random() * total
    acc = 0.0
    last = 0
    for k in sorted(weights):
        w = weights[k]
        if not w or w <= 0:
            continue
        last = k
        acc += w
        if x < acc:
            return k
    return last


def _tier_weights(tiers, total):
    """按总资源查档（tiers 已按下限降序）→ 该档星级权重表。"""
    for lo, table in tiers:
        if total >= lo:
            return table
    return tiers[-1][1]


def _pick_gun_rank(total):
    """普通人形星级：按四项总和查 GUN_STAR_TIERS 后标准轮盘。"""
    return _wheel(_tier_weights(GUN_STAR_TIERS, total))


def _pick_heavy_rank(tier=None):
    """重型人形星级：HEAVY_STAR_TIERS 档位轮盘。

    tier 缺省时用 HEAVY_STAR_TIER_USED；未知键回退到该缺省档。
    """
    table = HEAVY_STAR_TIERS.get(tier or HEAVY_STAR_TIER_USED)
    if not table:
        table = HEAVY_STAR_TIERS[HEAVY_STAR_TIER_USED]
    return _wheel(table)


def _cost_quad(costs):
    """成本四元组 → (mp, ammo, mre, part, total)；非 dict / 缺键按 0。"""
    vals = []
    for k in ("mp", "ammo", "mre", "part"):
        try:
            vals.append(max(0, int((costs or {}).get(k) or 0)))
        except (TypeError, ValueError):
            vals.append(0)
    return vals[0], vals[1], vals[2], vals[3], sum(vals)


# --------------------------------------- 制造状态对账（Index/index 登录结算）
# 导入官方存档时只带 develop_*_act_info（客户端可见的制造记录），本地移植内部键
# _*_build_pending 在导出时被清洗掉 → 导入后是空的。旧「领取全部」遍历
# pending ∪ act 的并集、_collect_equip 又从 act 兜底取 equip_id，于是把 act
# 里的记录当成品白送（不扣资源/契约，也不看倒计时）——「2 个栏位却领出 4 个」
# 就是这类不同步。这里在登录结算时把 act 行里的产物 id 补进 pending，让后续
# 领取走正常路径（_collect_gate 看倒计时 + 付费）。
# 口径：**只补不清**（pending 已有的槽一律不动），幂等，可反复调用。
OUTHOUSE_DEVELOP_ROOMS = {"101": "gun", "102": "equip"}


def _normalize_equip_acts(d):
    """develop_equip_act_info 归一成 dict（键 = str(build_slot)），返回搬了几行。

    官方存档里该键可能是 **list**，本服写入口径是 dict 键=slot；两种形状
    混存时 `acts.get(slot)` 读不到行，后续领取/开工还会把整个 list 覆盖成
    {}（丢记录）。这里只做形状归一，不删不改行内容。

    空 list（`[]`，官方存档的常见形态）**不动**：没有行可搬，也没必要为
    它写一次盘；等到真正写入制造行时 _equip_acts 会按老口径转成 dict。
    """
    acts = d.get("develop_equip_act_info")
    if not isinstance(acts, list) or not acts:
        return 0
    rows = [r for r in acts if isinstance(r, dict)
            and r.get("build_slot") not in (None, "")]
    _equip_acts(d)
    return len(rows)


def _reconcile_pending(d, kind):
    """act 行 → _*_build_pending 单向补齐（只补不清），返回补了几条。"""
    key = _pending_key(kind)
    pending = d.get(key)
    if not isinstance(pending, dict):
        pending = d[key] = {}
    n = 0
    for slot, row in _act_rows_of(d, kind):
        ident = _develop_ident(kind, row)
        if not ident:
            continue
        try:
            cur = int(pending.get(str(slot), 0) or 0)
        except (TypeError, ValueError):
            cur = 0
        if cur:
            continue                      # 已有产物 id：不覆盖（只补不清）
        pending[str(slot)] = str(ident)
        n += 1
    return n


def _outhouse_want(d, row):
    """该 outhouse 行按制造 act 应有的 (build_num, build_starttime) 字符串。

    101 = 人形建造室 → develop_act_info 条数；
    102 = 装备制造室 → develop_equip_act_info + develop_fairy_act_info 条数
    （装备与妖精共用同一批制造栏位，见 Fairy/develop 的占用集合并）。
    build_starttime 取这些 act 里最早的 start_time（客户端按它画进度）；
    条数 0 → ("0", "0")。

    L1 里 101/102 各只有一行（一间房），而制造栏位有 max_build_slot /
    max_equip_build_slot 个，所以这里按**房间**统计全部 act 条数
    （= 正在建造的件数）；Gun/developGun 老实现是「room_id==build_slot 那一行
    build_num += 1」，只有槽 1 会命中，两者口径不同 —— 本函数按 ask 的
    「与 act 条数对齐」执行，开工/领取/登录三处都调它，保证不会再对不上。

    **102 同时也是救助站宠物房**：本服 102~105 是四个宠物房（见
    RESCUE_PET_FURNITURE，handlers.py:790），但可领养状态只由
    build_tmp_data 承载（settle_rescue_pets / _rescue_pets_due /
    _establish_build_result 都只读它，见 handlers.py:826、850、953），
    build_num/build_starttime 只被工厂建造界面读，所以这里照常对齐、不动
    build_tmp_data。
    """
    etype = str(row.get("establish_type") or "")
    kind = OUTHOUSE_DEVELOP_ROOMS.get(etype)
    if not kind:
        return None
    acts = _act_rows_of(d, kind)
    if etype == "102":
        acts = acts + _act_rows_of(d, "fairy")
    starts = []
    for _slot, a in acts:
        try:
            st = int(float(a.get("start_time") or 0))
        except (TypeError, ValueError):
            continue
        if st > 0:
            starts.append(st)
    return str(len(acts)), (str(min(starts)) if starts else "0")


def _apply_outhouse_row(d, row):
    """单行对齐 build_num/build_starttime，返回改动了几列（0/1/2）。"""
    want = _outhouse_want(d, row)
    if want is None:
        return 0
    n = 0
    if str(row.get("build_num") or "0") != want[0]:
        row["build_num"] = want[0]
        n += 1
    if str(row.get("build_starttime") or "0") != want[1]:
        row["build_starttime"] = want[1]
        n += 1
    return n


def _sync_outhouse_build(d, etype):
    """把该类型（"101"/"102"）的 outhouse 行 build_num/build_starttime 对齐 act。

    与 settle_develop_reconcile 的登录对账**同一口径**（都走 _outhouse_want），
    区别只是这里在写制造行的当下就同步，客户端不必等重登才看到正确进度。
    返回改动的列数。
    """
    n = 0
    for row in d.get("outhouse_establish_info") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("establish_type") or "") != str(etype):
            continue
        n += _apply_outhouse_row(d, row)
    return n


def _align_outhouse_build(d):
    """outhouse_establish_info 的 101/102 行 build_num/build_starttime 对齐 act 条数。

    口径见 _outhouse_want。只动这两列，幂等；返回改动列数。

    注：102 在本服救助站注释里也是宠物房（领养数据源是 build_tmp_data，不是
    build_num/build_starttime），两列只被工厂建造界面读，改它不影响领养红点。
    """
    outhouse = d.get("outhouse_establish_info")
    if not isinstance(outhouse, list):
        return 0
    n = 0
    for row in outhouse:
        if isinstance(row, dict):
            n += _apply_outhouse_row(d, row)
    return n


def settle_develop_reconcile(d):
    """登录结算：制造 act 行与 _*_build_pending / outhouse 建造列对齐（幂等）。

    · 先把 develop_equip_act_info 的形状归一成 dict（官方存档是 list）；
    · 三类制造逐条 act：pending 里该槽没有产物 id → 用 act 的
      equip_id/gun_id/fairy_id 补进去（只补不清，已有值不覆盖）；
    · outhouse_establish_info 的 101/102 行 build_num/build_starttime 与
      act 条数对齐。
    返回本次改动条数（没差异 = 0，调用方据此决定是否写盘）。
    """
    n = _normalize_equip_acts(d)
    for kind in ("gun", "equip", "fairy"):
        n += _reconcile_pending(d, kind)
    n += _align_outhouse_build(d)
    return n


def _develop_reconcile_due(d):
    """预检：不写盘也能判断有没有要对账的差异（避免每次登录都落盘）。"""
    acts = d.get("develop_equip_act_info")
    if isinstance(acts, list) and any(
            isinstance(r, dict) and r.get("build_slot") not in (None, "")
            for r in acts):
        # 官方存档形态是 list：有行要搬成 dict 才算差异（空 list / 全无
        # build_slot 的残行不动，_normalize_equip_acts 返回 0，不会空写盘）
        return True
    for kind in ("gun", "equip", "fairy"):
        pending = d.get(_pending_key(kind))
        if not isinstance(pending, dict):
            pending = {}
        for slot, row in _act_rows_of(d, kind):
            if not _develop_ident(kind, row):
                continue
            try:
                cur = int(pending.get(str(slot), 0) or 0)
            except (TypeError, ValueError):
                cur = 0
            if not cur:
                return True
    outhouse = d.get("outhouse_establish_info")
    if isinstance(outhouse, list):
        for row in outhouse:
            if not isinstance(row, dict):
                continue
            want = _outhouse_want(d, row)
            if want is None:
                continue
            if (str(row.get("build_num") or "0") != want[0]
                    or str(row.get("build_starttime") or "0") != want[1]):
                return True
    return False


def settle_develop_reconcile_now():
    """没差异就不写盘（与其它 settle_*_now 同口径）。"""
    if not _develop_reconcile_due(state.load()):
        return 0
    return state.mutate(settle_develop_reconcile,
                        "settleDevelopReconcile: 制造 act/pending/建造列对账")


def _is_additional_row(row):
    """5005 col47 is_additional 真值判定。

    两种数据形态都要识别：data/stc/5005.json 落盘是字符串 "0"/"1"，
    port 导出（tables2/5005.json）是 JSON 布尔 true/false（实测各 59 行
    真值）。布尔 True 的 str() 是 "True"，只按 "1" 比对会漏判。
    """
    try:
        v = row[47]
    except (IndexError, TypeError):
        return False
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    return str(v).strip() == "1"


def _gun_row_type(row):
    """5005 行 → GFTool 枪种号（col9 是 HG/SMG/RF/AR/MG/SG 编号，AR/RF 互换）。"""
    try:
        return GUN_COL9_TO_TYPE.get(int(row[9]))
    except (IndexError, TypeError, ValueError):
        return None


def roll_gun(mp, ammo, mre, part, input_level=0, build_heavy=0,
             costs=None, rate_target=None, *, tier_notes=None):
    """按 GFTool 骨架滚一个人形（5005 表）。

    2026-11-16 逻辑重写（用户拍板，骨架取自 iop.js）：
    - 星级：普通/特殊按四项总和查 GUN_STAR_TIERS（自定义，非官方）后标准
      轮盘；重型按 HEAVY_STAR_TIERS 三档 —— input_level=1/2/3 → 档 1/2/3
      （见 _heavy_tier_from_level；0/负数/非数字归 1 档，>3 钳到 3 档）。
      2026-11-18 设备日志实证 lv=1/2/3 分别落 tier=1/2/3；三档分布经
      6 万次离线抽样与配置吻合（tier3 不出 3★，5★ 18%→23%→30%）。
    - 候选枪种：满足 GUN_GATES（重型用 GUN_GATES_HEAVY）的枪种集合。普通
      池 type6(SG) 恒不进（SG 只在重型出），5005 obtain=1 本来也没有 SG 行。
    - 池：flagged 里 rank 命中、枪种在候选集内、且非联动（col47）的行。
    - 权重：_iop_gun_weight(id, rank, gtype) × GUN_TYPE_MUL[gtype](资源)。
      个体权重来自 tools/iop_weights.json（GFTool 的 creatTdollInfo_* w），
      缺文件/缺 id 时走同 (星,枪种) 中位数 → 同星中位数 → 100。
    - 空池兜底（每次打日志）：先退到同 rank 任意枪种，再退到原 flagged 池。
    - 保留 5068 narrowed 池与 _obtain_flags 过滤（未动）。
    5005 列：r[9]=type(AR/RF 与 GFTool 互换) r[10]=rank r[11]=建造秒
    r[49]=obtain_ids。
    """
    req = {"input_level": input_level, "build_heavy": build_heavy}
    formula, lv, _special = _formula_of("gun", req, costs)
    rows = [r for r in _stc_rows("5005")
            if r and int(r[0]) < 9000 and not _is_additional_row(r)]
    cmp_, ammo_, mre_, part_, total = _cost_quad(
        {"mp": mp, "ammo": ammo, "mre": mre, "part": part})
    heavy = bool(int(build_heavy or 0)) or formula["obtain"] == 2
    flagged = [r for r in rows
               if str(formula["obtain"]) in _obtain_flags(r, 49)]
    stc_row = formula.get("stc_5068")
    if stc_row is not None:
        ids = set(_formula_5068_gun_ids(stc_row))
        narrowed = [r for r in rows if int(r[0]) in ids]
        if narrowed:
            flagged = narrowed
        else:
            print("[develop] 5068 row=%s preview 无有效 5005 id -> 回退旧池"
                  % stc_row.get("id"), flush=True)

    # 星级
    heavy_tier = _heavy_tier_from_level(input_level) if heavy else None
    if heavy:
        rank = _pick_heavy_rank(heavy_tier)
    else:
        rank = (next((int(r[10]) for r in flagged if int(r[0])==rate_target),0)
                if rate_target else _pick_gun_rank(total))

    # 候选枪种（门槛）+ 乘数
    gates = GUN_GATES_HEAVY if heavy else GUN_GATES
    muls = GUN_TYPE_MUL_H if heavy else GUN_TYPE_MUL
    args = (cmp_, ammo_, mre_, part_, total)
    cand = set()
    for t, gate in gates.items():
        try:
            if gate(*args):
                cand.add(t)
        except (TypeError, ValueError):
            continue

    def _weighted_pool(rows_in):
        w = {}
        for r in rows_in:
            gtype = _gun_row_type(r)
            if gtype not in cand:
                continue
            try:
                gid = int(r[0])
            except (IndexError, TypeError, ValueError):
                continue
            base = _iop_gun_weight(gid, rank, gtype)
            mul = muls.get(gtype)
            try:
                m = mul(*args) if mul else 1.0
            except (TypeError, ValueError):
                m = 1.0
            w[gid] = base * m
        return w

    same_rank = [r for r in flagged if int(r[10]) == rank]
    w = _weighted_pool(same_rank)
    if rate_target:
        ranks=_tier_weights(GUN_STAR_TIERS,total)
        return (ranks.get(rank,0)/sum(ranks.values()) *
                w.get(rate_target,0)/sum(w.values())) if w and sum(w.values()) else 0.0
    picked_id = _wheel(w) if w else 0
    if not picked_id:
        print("[develop] 空池兜底1：rank=%s 候选枪种=%s heavy=%s 资源=%s "
              "-> 退到同 rank 任意枪种" % (rank, sorted(cand), heavy, args),
              flush=True)
        pool = same_rank
        if not pool:
            print("[develop] 空池兜底2：rank=%s 在 flagged(%d 行) 里没有 "
                  "-> 退到原 flagged 池任意 rank"
                  % (rank, len(flagged)), flush=True)
            pool = flagged or [r for r in rows if int(r[10]) == rank] or rows
        if not pool:
            return 0
        pick = random.choice(pool)
    else:
        pick = None
        for r in same_rank:
            try:
                if int(r[0]) == picked_id:
                    pick = r
                    break
            except (IndexError, TypeError, ValueError):
                continue
        if pick is None:
            pick = random.choice(same_rank)
    print("[develop] formula=%s lv=%s heavy=%s tier=%s costs=%s -> gun=%s "
          "rank=%s type=%s(GFTool) col9=%s dur=%s"
          % (formula["id"], lv, heavy,
             heavy_tier if heavy else "-", costs, pick[0],
             pick[10], _gun_row_type(pick), pick[9],
             _develop_duration("gun", pick[0])), flush=True)
    # 档位落盘：logcat 会被重启清空，复核要能从 content/player/l1.changes.log
    # 直接 grep tier=1/2/3。input_level 只能证明客户端发了档位，证明不了
    # 服务端真的按哪一档出货，所以把 tier 单独写一行到持久日志。
    note = "develop tier formula=%s lv=%s heavy=%s tier=%s -> gun=%s rank=%s" % (
        formula["id"], lv, heavy, heavy_tier if heavy else "-", pick[0], pick[10])
    if tier_notes is None:
        state.log_note(note)
    else:
        tier_notes.append(note)  # 锚定多槽仍可能整单拒绝，由调用方在提交后记录。
    return pick[0]



@handler("Gun/developGun")
def develop_gun(uid, req):
    """人形制造（建造）。请求 {mp,ammo,mre,part,build_slot,input_level}
    （M4 实抓 + RequestDevelopGun::Request 字面量定案）。扣资源 → 在
    outhouse_establish_info 对应房间写建造计时。

    单件重型：请求不含 build_heavy（RequestDevelopGun 无该字段），服务端按
    input_level>=1 派生 heavy=1（普通单件历史实抓 36/36 条 input_level=0，
    重型面板 3/3 条为 1/3），见下方实现处注释。

    响应键：`gun_id` 是客户端 RequestDevelopGun.SuccessJsonHandleData 唯一
    读取的字段（反汇编定案），客户端拿它查 5005.develop_duration 起倒计时。
    M5：gun_id 由 5005 基础池真随机滚出，暂存 L1 `_build_pending`，收集时
    落 gun_with_user_info。
    记账守卫（2026-10-19 返修）：mp/ammo/mre/part 为负或余额不足 → 整单拒绝
    （不扣资源、不写建造行），响应 gun_id=0。"""
    slot = str(_arg_int(req.get("build_slot"), 1) or 1)
    mp = _arg_int(req.get("mp"), 0)
    ammo = _arg_int(req.get("ammo"), 0)
    mre = _arg_int(req.get("mre"), 0)
    part = _arg_int(req.get("part"), 0)
    heavy = _arg_int(req.get("build_heavy"), 0)
    if None in (mp, ammo, mre, part, heavy) or min(mp, ammo, mre, part) < 0:
        state.log_note("Gun/developGun 非法请求，整单拒绝 mp=%r ammo=%r "
                       "mre=%r part=%r heavy=%r"
                       % (req.get("mp"), req.get("ammo"), req.get("mre"),
                          req.get("part"), req.get("build_heavy")))
        d = state.load()
        return {"gun_id": 0,
                "develop_act_info": d.get("develop_act_info", []),
                "outhouse_establish_info": d.get("outhouse_establish_info", []),
                "user_info": state.ui(d)}
    # 单件重型面板不发 build_heavy：RequestDevelopGun 没有该字段（M4 实抓 +
    # 2026-11-17 实机复核，req 只有 mp/ammo/mre/part/build_slot/input_level），
    # 重型面板「开始制造」也走本端点。单件 Gun/developGun 历史 36 条
    # input_level=0 全部是普通面板，重型面板 3 条为 1/3（special_develop_input
    # 的档位下标）→ input_level>=1 即派生 heavy，让 HEAVY_STAR_TIERS 三档在
    # 单件路径生效（2026-11-17 实机 FAIL 修复）。
    if not heavy and _formula_input_level(req) >= 1:
        heavy = 1
    formula_req = dict(req)
    formula_req["build_heavy"] = heavy
    formula, lv, _special = _formula_of("gun", formula_req,
                                        {"mp": mp, "ammo": ammo,
                                         "mre": mre, "part": part})

    def apply(d):
        ok, why = _wallet_payable(d, {"mp": mp, "ammo": ammo,
                                      "mre": mre, "part": part})
        if not ok:
            return {"why": why, "row": None, "gun_id": 0, "act": None}
        # 人形制造契约 item 1 × 1：不足整单拒绝（旧实现直接扣成负数）
        cok, cwhy = _contract_payable(d, 1, 1)
        if not cok:
            return {"why": cwhy, "row": None, "gun_id": 0, "act": None}
        gun_id = roll_gun(mp, ammo, mre, part,
                          input_level=lv, build_heavy=heavy,
                          costs={"mp": mp, "ammo": ammo,
                                 "mre": mre, "part": part})
        state.add_wallet(d, mp=-mp, ammo=-ammo, mre=-mre, part=-part)
        u = state.ui(d)
        state.add_item(d, 1, -1)   # 人形制造契约 X1
        row = state.find_slot(d, "outhouse_establish_info",
                              room_id=slot, establish_type="101")
        if row is not None:
            row["build_tmp_data"] = None
        d.setdefault("_build_pending", {})[slot] = str(gun_id)
        act = {"id": state.next_id(d, "develop_act_info"),
               "develop_type": "0", "item_type": "0", "build_slot": slot,
               "start_time": str(state.now()), "gun_id": str(gun_id),
               "wish_gun": "0", "is_produce": False}
        acts = d.setdefault("develop_act_info", [])
        acts[:] = [a for a in acts if str(a.get("build_slot")
                                          or a.get("slot")) != str(slot)]
        acts.append(act)
        # 建造列（build_num/build_starttime）与 act 条数同步（口径同登录对账）
        _sync_outhouse_build(d, "101")
        # 任务进度（quest_progress 账本）：单件制造记 develop_gun + develop_all，
        # 重型档（input_level>=1 派生 heavy）另记 special_develop_gun。
        _quest_tick(d, "develop_gun", "develop_all")
        if heavy:
            _quest_tick(d, "special_develop_gun")
        return {"why": "", "row": row, "gun_id": gun_id, "act": act}

    res = state.mutate(
        apply, "Gun/developGun slot=%s mp=%d ammo=%d mre=%d part=%d"
               % (slot, mp, ammo, mre, part))
    if not isinstance(res, dict):
        res = {"why": "err", "gun_id": 0}
    gun_id = int(res.get("gun_id") or 0)
    if res.get("why"):
        state.log_note("Gun/developGun 未落账 slot=%s mp=%d ammo=%d mre=%d "
                       "part=%d 原因=%s" % (slot, mp, ammo, mre, part,
                                            res["why"]))
    else:
        state.log_note("Gun/developGun -> gun=%d" % gun_id)
    d = state.load()
    return {"gun_id": gun_id,
            "develop_act_info": d.get("develop_act_info", []),
            "outhouse_establish_info": d.get("outhouse_establish_info", []),
            "user_info": state.ui(d)}


def _multi_gun_slots(d, num):
    """批量建造取 num 个空槽（升序取最小的 num 个）；不够 → None。

    空槽判据与 `_multi_slots` 的 occupied 集合同口径：1..max_build_slot 里
    既不在 `_build_pending`、也没有 `develop_act_info` 行的槽。
    """
    try:
        max_slot = int(state.ui(d).get("max_build_slot") or 0)
    except (TypeError, ValueError):
        max_slot = 0
    if max_slot <= 0:
        max_slot = 4
    occupied = set()
    for k in (d.get("_build_pending") or {}):
        occupied.add(str(k))
    for a in d.get("develop_act_info") or []:
        if isinstance(a, dict):
            occupied.add(str(a.get("build_slot") or a.get("slot") or ""))
    free = [s for s in range(1, max_slot + 1) if str(s) not in occupied]
    if len(free) < num:
        return None
    return free[:num]


@handler("Gun/developMultiGun")
def develop_multi_gun(uid, req):
    """人形批量 / 重型建造（工厂批量面板 → 确认框「开始制造」）。

    请求器 = RequestBatchDevelopGun（meta 94912，本轮 `lit_slot.py --scan 94912`
    复核键序）：`mp, ammo, mre, part, input_level, build_quick, build_multi,
    build_heavy`（实抓体见设备 requests.log，如
    `{"mp":1000,...,"input_level":1,"build_quick":1,"build_multi":2,
    "build_heavy":1}`）。mp/ammo/mre/part 是**单件**成本：客户端
    SuccessJsonHandleData 用 developNum 相乘后本地扣款（94913 0x27dda24
    `msub w1, w24, w23, w21` → set_mp，其余三项同款）。

    build_heavy 不是独立档位字段，而是请求构造点
    BatchDevelopConfirmBoxController::RequestStartDevelop（meta 78256）里
    `type`（[x19+0x40]）== 2 的派生（94912 0x27dd2dc `ldr w8,[x19,#0x4c]` →
    `cmp w8,#2` → 写 1/0）。故这里直接吃请求里的 build_heavy（客户端已算好），
    缺省 0。

    重型星级档位：**input_level**（= FactoryResourceController._currentLevel，
    meta 78256 0x2aaa18c → w4）。客户端侧它是 1..3 的 1-based 特殊投入档下标
    （special_develop_input "1:3,20:5,50:10" 的第 1/2/3 条 = 3/5/10 个契约·
    核心），上界由 UpdateSPLevelButtonStatus（level == list.Count 关加号）
    锁为 3。服务端用 _heavy_tier_from_level(lv) 映射到 HEAVY_STAR_TIERS，
    lv==0（普通建造 type!=2 分支 get_currentLevel 返回 0）归一为 1 档。
    costs 不是档位：5068 dt=2 的七行四元组按枪种区分，同枪种只有一行。

    响应契约（RequestBatchDevelopGun::SuccessJsonHandleData，meta 94913，
    本轮 `dis_one.py 94913` + `lit_slot.py --scan 94913` 复核）：
      · 非快速（[0x44]=isQuick != 1）：循环 developNum 次（0x27dd58c 取
        [x27+0x48]），逐个读 `gun_ids[i]['id']`(Int) 与 `gun_ids[i]['slot']`
        (Int) → DevelopAction(0x28=gunId / 0x1c=slotId)；
      · 快速（isQuick == 1）：根数组逐行读 `gun_with_user_add` 内的
        `gun_with_user_id`、`gun_id` 字符串，转 Int64、Int32 建 Gun；并按
        `set_quickDevelop(quick - developNum*qi)` 本地扣（qi = type==2 时
        special_develop_quickInput=10，否则 1；94913 0x27dd51c/0x27dd77c）。
    该端点**不走 CheckONE**（94913 全量 661 行反汇编 grep
    `get_text|CheckONE|Decode|gzip` 零命中）→ 必须走标准 '#'+gzip 信封，
    **不能**进 PLAIN_ACK_ROUTES。

    记账：四资源 × developNum + 人形制造契约 item 1 × developNum（与客户端
    本地 msub 同口径）；快速分支产物立即落 gun_with_user_info 并扣 item 3
    × developNum × qi。出池复用 `roll_gun(..., build_heavy=heavy, costs=单件成本)`。
    """
    if not isinstance(req, dict):
        req = {}
    num = _arg_int(req.get("build_multi"), 1)
    if num is None:
        num = _arg_int(req.get("developNum"), 1)
    if num is None:
        num = 1
    num = max(1, min(10, num))
    # 保留 costs 首个字典覆盖顶层的规则，在 int() 截断小数或接受 bool 前筛掉非法成本。
    raw = req.get("costs")
    if isinstance(raw, list):
        raw = next((row for row in raw if isinstance(row, dict)), None)
    costs = {**req, **raw} if isinstance(raw, dict) else req
    per = _multi_costs({k: costs[k] for k in state.WALLET_KEYS
                        if type(costs.get(k)) in (int, str)})
    total = {k: v * num for k, v in per.items()}
    lv = _arg_int(req.get("input_level"), 0)
    lv = 0 if lv is None else max(0, lv)
    quick = bool(_arg_int(req.get("build_quick"), 0))
    heavy = _arg_int(req.get("build_heavy"), 0)
    heavy = 0 if heavy is None else max(0, heavy)
    qi = max(1, _game_config_int("special_develop_quickInput", 10)) if heavy else 1
    tier_notes = []

    class _MultiDevelopReject(Exception):
        pass

    def apply(d):
        if min(per.values()) <= 0:
            raise _MultiDevelopReject("invalid-costs")
        slots = _multi_gun_slots(d, num)
        if slots is None:
            raise _MultiDevelopReject("slot-range")
        # 快速分支预检 item 3 × num × qi：契约不足整单拒绝，
        # 不能先落行再「持有点到为止」（旧实现会白送整单）。
        if quick and not _develop_quick_ok(d, num * qi):
            raise _MultiDevelopReject("no-quick-contract")
        if not _wallet_payable(d, total)[0]:
            raise _MultiDevelopReject("no-resource")
        # 人形制造契约 item 1 × num：不足整单拒绝（旧实现直接扣成负数）
        if not _contract_payable(d, 1, num)[0]:
            raise _MultiDevelopReject("no-contract")
        state.add_wallet(d, mp=-total["mp"], ammo=-total["ammo"],
                         mre=-total["mre"], part=-total["part"])
        state.add_item(d, 1, -num)
        acts = d.setdefault("develop_act_info", [])
        pending = d.setdefault("_build_pending", {})
        now = state.now()
        built = []
        for s in slots:
            try:
                gid = roll_gun(per["mp"], per["ammo"], per["mre"], per["part"],
                               input_level=lv, build_heavy=heavy, costs=dict(per),
                               tier_notes=tier_notes)
            except Exception as exc:
                raise _MultiDevelopReject("pool") from exc
            if type(gid) is not int or gid <= 0:
                raise _MultiDevelopReject("pool")
            built.append((s, gid))
            pending[str(s)] = str(gid)
            acts[:] = [a for a in acts if str((a or {}).get("build_slot")
                                              or (a or {}).get("slot")) != str(s)]
            acts.append({"id": state.next_id(d, "develop_act_info"),
                         "develop_type": "0", "item_type": "0",
                         "build_slot": str(s), "start_time": str(now),
                         "gun_id": str(gid), "wish_gun": "0",
                         "is_produce": False})
        _quest_tick(d, "develop_gun", "develop_all", n=num)
        if heavy:
            _quest_tick(d, "special_develop_gun", n=num)
        qrows = []
        if quick:
            # 快速分支：客户端直接按响应建 Gun 对象，服务端必须真落行，
            # 且 gun_with_user_id 与本地行 id 一致（下次全量同步才对得上）。
            for s, gid in built:
                try:
                    grow = _new_gun_row(d, gid)
                    instance = str(grow["id"])
                    if not instance.isdecimal() or int(instance) <= 0 or grow["gun_id"] != str(gid):
                        raise ValueError("invalid gun instance")
                    d.setdefault("gun_with_user_info", []).append(grow)
                    _gun_collect_add(d, gid)
                except Exception as exc:
                    raise _MultiDevelopReject("pool") from exc
                qrows.append(grow)
                pending.pop(str(s), None)
            acts[:] = [a for a in acts if str((a or {}).get("build_slot")
                                              or (a or {}).get("slot"))
                       not in set(str(s) for s, _g in built)]
            # 同一把锁内已预检，按重型倍率扣满。
            paid, ok = _pay_quick_item(d, num * qi)
            if not ok or paid != num * qi:
                raise _MultiDevelopReject("no-quick-contract")
            # 客户端本地 set_quickDevelop(quick - developNum*qi)：qi 在 type==2
            # （重型）时取 special_develop_quickInput，否则 1。服务端只在存档
            # 里已有该字段时同步扣（缺字段不凭空造，见 open）。
            u = state.ui(d)
            if u.get("quickDevelop") is not None:
                try:
                    cur = int(u.get("quickDevelop") or 0)
                except (TypeError, ValueError):
                    cur = 0
                u["quickDevelop"] = str(max(0, cur - num * qi))
        return built, qrows

    try:
        built, qrows = state.mutate(
            apply, "Gun/developMultiGun n=%s costs=%s heavy=%s quick=%s lv=%s"
                   % (num, total, heavy, quick, lv))
    except _MultiDevelopReject as exc:
        return {"_multi_develop_error": str(exc)}
    for note in tier_notes:
        state.log_note(note)
    print("[develop] Gun/developMultiGun n=%s per=%s heavy=%s quick=%s lv=%s "
          "-> %s" % (num, per, heavy, quick, lv, built), flush=True)
    if quick:
        # 94913 0x27dd478：快速根数组，两个 ID 均为字符串，否则 LitJson 转换失败。
        return [{"gun_with_user_add": {"gun_with_user_id": str(row["id"]),
                                       "gun_id": row["gun_id"]}}
                for row in qrows]
    gun_ids = [{"id": gid, "slot": s} for s, gid in built]
    d = state.load()
    return {"gun_ids": gun_ids,
            "develop_act_info": d.get("develop_act_info", []),
            "outhouse_establish_info": d.get("outhouse_establish_info", []),
            "gun_with_user_info": d.get("gun_with_user_info", []),
            "user_info": state.ui(d)}


def _rescue_cost(row):
    """救助站领养单价 → (build_coin, gem)。

    build_tmp_data = "<furniture_id>,<build_coin>,<gem>,<establish_type>,<pet_name>"
    （handlers._rescue_build_tmp 已用官方样本 + 家具表 bonus_id 闭合验证），
    与 Friend/dormInfo 的 establish_build_result 逐字同源。
    build_coin 货币 = user_info.coin1（电池，见 Dorm/get_build_coin 注释）。
    """
    parts = str(row.get("build_tmp_data") or "").split(",")
    bc = int(parts[1]) if len(parts) >= 5 and parts[1].strip().isdigit() else 0
    gm = int(parts[2]) if len(parts) >= 5 and parts[2].strip().isdigit() else 0
    return bc, gm


# ---- 资料室「编撰作战报告」（establish_type 201）-----------------------------
# 客户端契约（2026-10-17 实抓 + 反汇编 RequestEstablishBuildStart）：
#   请求 {establish_type, num, payway, is_quick, cost_id}
#     payway = "build_coin"（电池）/ 其它币种；cost_id = 加速道具 id
#     （505=钻石、506=电池，见 game_config accelerate_write "505:300;506:7500"）。
#   响应：非加速 {}（客户端自己按本地表扣电池/全局经验并起计时器）；
#         加速 {"EstablishBuild": package}（Package::GetPackage 读 'EstablishBuild'）。
#   产物 = 礼物 200001 作战报告书（每本 3000 全局经验）/ 200002 特种报告书
#   （每本 10000 经验、5 电池）—— 客户端 5087 表 gift_item 行实证。
#   计时器长度 = 设施 205（计算机）当前等级 parameter_1（lv10 = 14400 秒），
#   客户端每帧用 Data.GetExpGiftProduceTime() 重算，所以服务端只写 start/num。
REPORT_GIFT_NORMAL = 200001
REPORT_GIFT_SP = 200002


def _report_build_time(d):
    """一本作战报告书的实际撰写时长（秒）= 资料室计算机 205 当前等级参数。"""
    v = _establish_param(d, 205, 1)
    return v if v and v > 0 else 14400


def _report_quick_cost(sec):
    """加速完成费用（客户端 UI 实测：14400s → 70..72 钻石 / 1740..1785 电池）。
    钻石 = ceil(秒/200)；电池 = round(秒/8.07)（客户端本地扣的是同一批常量，
    误差 ±1 会在下次 home 刷新时被服务端值校正）。"""
    return max(1, (int(sec) + 199) // 200), max(1, int(round(int(sec) / 8.07)))


def _grant_report_gift(d, gift_id, num):
    """把 N 本报告书写进 gift_with_user_info（礼物行口径，同 _chess_grant_gift）。"""
    if num <= 0:
        return
    _chess_grant_gift(d, int(gift_id), int(num))


def _report_estab_row(d, etype):
    for r in d.get("outhouse_establish_info") or []:
        if str(r.get("establish_type")) == str(etype):
            return r
    return None


@handler("Outhouse/establish_build")
def establish_build(uid, req):
    """开始建造/编撰（RequestEstablishBuildStart → 'Outhouse/establish_build'）。

    报告书（201）：扣 num×3 电池 + num×3000 全局经验（客户端同步本地扣一次，
    服务端落同一笔，避免下次 home 又把经验刷回来）；写 build_starttime/num，
    计时结束后客户端打 establish_build_finish 取产物。
    加速（is_quick）：立即产出并返回 EstablishBuild 包，按剩余时间扣钻石/电池。
    """
    etype = str(req.get("establish_type") or "201")
    try:
        num = int(req.get("num") or 0)
    except (TypeError, ValueError):
        num = 0
    quick = bool(req.get("is_quick"))
    payway = str(req.get("payway") or "")
    try:
        cost_id = int(req.get("cost_id") or 0)
    except (TypeError, ValueError):
        cost_id = 0
    now = state.now()

    def apply(d):
        row = _report_estab_row(d, etype)
        pkg = _package()
        if row is None:
            return {"EstablishBuild": pkg}
        if etype == "201":
            if num <= 0:
                return {"EstablishBuild": pkg}
            if quick:
                sec = _report_build_time(d)
                gem_cost, bc_cost = _report_quick_cost(sec)
                if cost_id == 505 or payway in ("gem", "gem_pay"):
                    state.add_res(d, gem=-gem_cost)
                elif cost_id == 506 or payway == "build_coin":
                    pass           # 电池（buildCoin）是客户端本地资源，不落 coin1
                elif cost_id > 0:
                    state.add_item(d, cost_id, -gem_cost)
                _grant_report_gift(d, REPORT_GIFT_NORMAL, num)
                pkg["gift"] = "%d-%d" % (REPORT_GIFT_NORMAL, num)
                row["build_starttime"] = "0"
                row["build_num"] = "0"
                row["build_tmp_data"] = None
                return {"EstablishBuild": pkg}
            # 非加速：扣全局经验（item 507），起 4h 计时器；电池由客户端本地扣
            u = state.ui(d)
            have_bc = int(u.get("coin1") or 0)
            have_exp = _item_number(d, 507)
            n = min(num, have_exp // 3000 if have_exp >= 3000 else num)
            if n <= 0:
                return {"EstablishBuild": pkg}
            state.add_item(d, 507, -(3000 * n))
            row["build_starttime"] = str(now)
            row["build_num"] = str(n)
            row["build_tmp_data"] = "%d:%d" % (REPORT_GIFT_NORMAL, n)
            return {}
        # 其它设施维持旧语义：只写计时器，产物由 finish 决定
        row["build_starttime"] = str(now)
        row["build_num"] = str(num)
        return {}

    res = state.mutate(apply, "Outhouse/establish_build type=%s num=%d quick=%s "
                             "payway=%s cost=%s"
                             % (etype, num, quick, payway, cost_id))
    state.log_note("Outhouse/establish_build -> %s"
                   % json.dumps(res, ensure_ascii=False)[:300])
    return res


@handler("Outhouse/establish_build_finish")
def establish_build_finish(uid, req):
    """建造完成（实抓请求 {"establish_type":103,"payway":"build_coin",
    "is_quick":false,"cost_id":0}，logs/mission_bodies.log:9580）。

    响应**必须**含 'EstablishBuild' 包：RequestEstablishBuildEnd::
    SuccessJsonHandleData（VA 0x2b130c4）= Package::.ctor(resp) +
    Package::GetPackage(name='EstablishBuild')（rtkeys 95201 实证），缺了它
    产物落不了地。客户端随后自己按本地表扣 build_coin/gem
    （UserInfo::get_buildCoin/get_gem + set_*，VA 0x2b1433c-0x2b14444），
    所以服务端只在**有产物**时动账、不重复扣。

    产物：
      · 人形建造室（establish_type 101）：_build_pending 里的枪 → 落 gun 行，
        包内 gun_id（成本在 Gun/developGun 已扣）；
      · 宠物房：房间行的 furniture_id / build_tmp_data 里带宠物家具
        （家具表 classes/type==299）时产出一只宠物 —— 家具实例行 + 追加进
        explore_info.pets（客户端 ExploreData::GetPets VA 0x2de19d0 用
        GameData.listFurniture 按实例 id 解析，查不到就静默丢弃）。
    """
    etype = str(req.get("establish_type") or "101")
    quick = bool(req.get("is_quick"))
    payway = str(req.get("payway") or "")

    def apply(d):
        rows = [r for r in d.get("outhouse_establish_info") or []
                if str(r.get("establish_type")) == etype]
        row = rows[0] if rows else None
        pkg = _package()
        if etype == "201" and row is not None:
            # 资料室办公桌：build_num 本是报告书数量，build_tmp_data = "礼物id:数量"
            try:
                num = int(row.get("build_num") or 0)
            except (TypeError, ValueError):
                num = 0
            if num > 0:
                gift_id = REPORT_GIFT_NORMAL
                tmp = str(row.get("build_tmp_data") or "")
                head = tmp.split(":", 1)[0]
                if head.isdigit():
                    gift_id = int(head)
                if quick:
                    sec = max(0, int(row.get("build_starttime") or 0)
                              + _report_build_time(d) - state.now())
                    gem_cost, bc_cost = _report_quick_cost(sec)
                    try:
                        cost_id = int(req.get("cost_id") or 0)
                    except (TypeError, ValueError):
                        cost_id = 0
                    if cost_id == 505 or payway in ("gem", "gem_pay"):
                        state.add_res(d, gem=-gem_cost)
                    elif cost_id == 506 or payway == "build_coin":
                        pass       # 电池（buildCoin）由客户端本地扣与持久化
                    elif cost_id > 0:
                        state.add_item(d, cost_id, -gem_cost)
                _grant_report_gift(d, gift_id, num)
                pkg["gift"] = "%d-%d" % (gift_id, num)
                row["build_starttime"] = "0"
                row["build_num"] = "0"
                row["build_tmp_data"] = None
        if etype == "101":                    # 人形建造室：取出 _build_pending 的枪
            for r in rows:
                slot = str(r.get("room_id") or "")
                pending = d.get("_build_pending") or {}
                gid = int(pending.pop(slot, 0) or 0)
                if gid:
                    d.setdefault("gun_with_user_info", []).append(
                        _new_gun_row(d, gid))
                    _gun_collect_add(d, gid)
                    pkg["gun_id"] = list(pkg.get("gun_id") or []) + [gid]
                    acts = d.get("develop_act_info") or []
                    d["develop_act_info"] = [a for a in acts
                                             if str(a.get("build_slot")
                                                    or a.get("slot")) != slot]
            # 建造列与剩余 act 条数同步（口径同登录对账，避免重登才纠正）
            _sync_outhouse_build(d, "101")
        pet_ids = _pet_furniture_ids()        # 宠物房：房间行里带宠物家具 id
        # 只在**有未领取产物**（build_tmp_data 非空，形如 "40202,600,600,103,2202"，
        # 首字段 = 该房产物）时才产出；产出成功才清空 → 重复调用不会刷宠物。
        bought = False
        if row is not None and pet_ids and row.get("build_tmp_data"):
            cand = []
            for tok in str(row.get("build_tmp_data") or "").replace("|", ",").split(","):
                tok = tok.strip()
                if tok in pet_ids and tok not in cand:
                    cand.append(tok)
            fid = str(row.get("furniture_id") or "")
            if fid in pet_ids and fid not in cand:
                cand.append(fid)
            # 领养成本（build_coin = coin1 电池 / gem）：payway 选币种，
            # 付不起就整单不做（产物留在房里，下轮还能领）。
            bc, gm = _rescue_cost(row)
            u = state.ui(d)
            need, have = ((gm, int(u.get("gem") or 0)) if payway == "gem"
                          else (bc, int(u.get("coin1") or 0)))
            if cand and (need <= 0 or have >= need):
                if need > 0:
                    if payway == "gem":
                        state.add_res(d, gem=-need)
                    else:
                        state.add_res(d, coin1=-need)
                        _rb_tick(d, "consume_build_coin", n=need)
                frows = d.setdefault("furniture_with_user_info", [])
                nid = max([int(x.get("id") or 0) for x in frows]
                          + [int(d.get("furniture_id_seq") or 0)]) + 1
                inst = []
                for f in cand:
                    frows.append({"id": str(nid), "dorm": "0", "x": -1, "y": -1,
                                  "furniture_id": str(f)})
                    inst.append(str(nid))
                    nid += 1
                d["furniture_id_seq"] = nid - 1
                _refresh_dorm_meta(d)
                ex = _explore_info(d)
                ex["pets"] = list(ex.get("pets") or []) + inst
                _rb_tick(d, "adopt_pet", n=len(inst))
                # 与 _grant_package 同口径：客户端 GetPackage 逐元素读
                # dorm_with_user_id / furniture_id，纯 int 会抛
                # JsonData not a dictionary（2026-10-14 实机定案）。
                pkg["furniture"] = [{"dorm_with_user_id": int(i),
                                     "furniture_id": f}
                                    for i, f in zip(inst, cand)]
                bought = True
                state.log_note("救助站领养 furniture=%s 实例=%s 付 %s=%d"
                               % (cand, inst, payway or "build_coin", need))
            elif cand:
                state.log_note("救助站领养失败：%s 不足（需 %d 有 %d），产物保留"
                               % (payway or "build_coin", need, have))
        if row is not None and (bought or not pet_ids
                                or not row.get("build_tmp_data")):
            row["build_starttime"] = "0"
            row["build_num"] = "0"
            row["build_tmp_data"] = None
            # 101/102 的建造列归制造对账管：这里写 0 后立刻按 act 条数纠正，
            # 否则登录对账每次都要改回来（无谓写盘），也与 _outhouse_want
            # 的口径打架。
            if etype in OUTHOUSE_DEVELOP_ROOMS:
                _sync_outhouse_build(d, etype)
        return row, pkg

    row, pkg = state.mutate(apply, "Outhouse/establish_build_finish type=%s "
                                   "quick=%s payway=%s" % (etype, quick, payway))
    state.log_note("Outhouse/establish_build_finish -> %s"
                   % json.dumps(pkg, ensure_ascii=False))
    d = state.load()
    return {"outhouse_establish_info": [row] if row else [],
            "EstablishBuild": pkg,
            "user_info": state.ui(d)}


# ---------------------------------------------------------------- 自己的名片设置
# 506 先校验 CheckONE，再按请求参数更新本地名片。拒绝时不要返回成功 ACK。
def _save_profile(route, edit):
    with state._lock:
        d = state.load()
        fi = d.get("user_friend_info")
        if not isinstance(fi, dict):
            fi = d["user_friend_info"] = {}
        error = edit(d, fi)
        if error:
            return {"__raw_text__": "error:202|" + error}
        state.save(d, route)
    return []


@handler("Friend/setCard")
def friend_set_card(uid, req):
    """头像、名片、主页背景和头像框一起保存，0 是有效选择。"""
    def apply(d, fi):
        for field in ("headpic_id", "card_id", "homebg_id", "frame_id"):
            value = req.get(field)
            if field == "card_id" and value is None:
                value = req.get("card", req.get("id"))
            if value is not None:
                fi[field] = str(_fi_int(value, fi.get(field, 0)))
    return _save_profile("Friend/setCard", apply)


@handler("Friend/setDorm")
def friend_set_dorm(uid, req):
    def apply(d, fi):
        if "dorm_id" in req:
            fi["dorm_id"] = str(_fi_int(req["dorm_id"], 0))
        for key in ("homebg_id", "home_bg_id", "bg_id"):
            if key in req:
                fi["homebg_id"] = str(_fi_int(req[key], 0))
                break
    return _save_profile("Friend/setDorm", apply)


@handler("Friend/setTeam")
def friend_set_team(uid, req):
    """team_id 指向实际梯队。group_id 是昼/夜展示位，两个位置都可以展示铁血。"""
    def apply(d, fi):
        tid, group = req.get("team_id"), req.get("group_id")
        if type(tid) is not int or tid <= 0 or type(group) is not int or group not in (1, 2):
            return "请选择有效的梯队和展示位。"
        # 沿用官方 L1 的展示字段和字符串类型，不把锁定、弹粮等仓库状态复制到名片。
        fields = ("id", "user_id", "gun_id", "gun_exp", "gun_level", "location", "position",
                  "pow", "hit", "dodge", "rate", "skill1", "skill2", "number", "equip1",
                  "equip2", "equip3", "favor", "skin", "soul_bond", "if_modification")
        guns = []
        for g in _rows_of(d, "gun_with_user_info"):
            if _fi_int(g.get("team_id")) != tid:
                continue
            if _fi_int(g.get("id")) <= 0 or _fi_int(g.get("gun_id")) <= 0:
                return "梯队成员已变化，请重新选择。"
            row = {k: str(_fi_int(g.get(k))) for k in fields}
            row.update(group_id=str(group), gun_with_user_id=row["id"],
                       zone_id=str(g.get("zone_id") or fi.get("f_zoneid") or "0"))
            guns.append(row)
        slots = [_fi_int(g.get("location")) for g in guns]
        if len(set(slots)) != len(slots) or any(not 1 <= i <= 5 for i in slots):
            return "梯队槽位异常，请重新编队。"
        guns.sort(key=lambda g: int(g["location"]))
        fairies = [dict(f, group_id=str(group), fairy_with_user_id=str(f["id"]))
                   for f in _rows_of(d, "fairy_with_user_info")
                   if guns and _fi_int(f.get("team_id")) == tid and _fi_int(f.get("id")) > 0]
        sangvis = []
        for team in _rows_of(d, "sangvis_team_with_user_info"):
            if _fi_int(team.get("team_id")) != tid:
                continue
            pool = {str(s["id"]): s for s in _rows_of(d, "sangvis_with_user_info") if s.get("id")}
            members = team.get("info") or {}
            if not isinstance(members, dict):
                return "融合势力梯队已变化，请重新选择。"
            for slot, info in members.items():
                if not isinstance(info, dict):
                    return "融合势力梯队已变化，请重新选择。"
                sid = str(info.get("sangvis_with_user_id") or 0)
                if sid == "0":
                    continue
                if sid not in pool or not 1 <= _fi_int(slot) <= 9:
                    return "融合势力梯队已变化，请重新选择。"
                sangvis.append(dict(pool[sid], group_id=str(group), location=str(slot),
                                    position=str(info.get("position") or 0), sangvis_with_user_id=sid))
        if bool(guns) == bool(sangvis):
            return "梯队为空或编队冲突，请重新选择。"
        for key, rows in (("team_info", guns), ("fairy_info", fairies), ("sangvis_info", sangvis)):
            default_group = 2 if key == "sangvis_info" else 1
            fi[key] = [r for r in _rows_of(fi, key)
                       if _fi_int(r.get("group_id"), default_group) != group] + rows
    if "team_id" in req or "group_id" in req:
        return _save_profile("Friend/setTeam", apply)
    # 保留旧成员数组入口。
    rows = req.get("team_info") or req.get("teams") or req.get("guns")
    if isinstance(rows, list):
        me = _self_friend_uid(state.load())
        clean = [_gun_row(x, user_id=me, group_id=1, idx=i)
                 for i, x in enumerate(rows) if isinstance(x, dict)]
        return _save_profile("Friend/setTeam", lambda d, fi: fi.update(team_info=clean))
    return {"__raw_text__": "error:202|请选择展示梯队。"}


@handler("Friend/setIntro")
def friend_set_intro(uid, req):
    text = str(req.get("intro") if req.get("intro") is not None
               else req.get("comment") or "")
    return _save_profile("Friend/setIntro", lambda d, fi: fi.update(intro=text))


@handler("Friend/setMedal")
def friend_set_medal(uid, req):
    """506 发整数数组，读取名片时需要包含时间和数量的行。"""
    def apply(d, fi):
        rows = req.get("medal", req.get("medal_list"))
        if rows is None and len(req) == 1:
            rows = next(iter(req.values()))
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            return "请重新选择勋章。"
        owned = {_fi_int(r.get("medal_id") or r.get("id")): r
                 for r in _rows_of(d, "medal_with_user_info") + _rows_of(fi, "medal_with_user")}
        medals = []
        for row in rows:
            if isinstance(row, dict):
                medals.append(row)
            elif type(row) is int and row > 0 and row in owned:
                medals.append(dict(owned[row], id=row))
            else:
                return "请重新选择已获得的勋章。"
        fi["medal"] = medals
    return _save_profile("Friend/setMedal", apply)


@handler("Friend/setMedalIsVisible")
def friend_set_medal_visible(uid, req):
    vis = req.get("medal_is_visible", req.get("is_visible"))
    if vis is None and len(req) == 1:
        vis = next(iter(req.values()))
    if vis not in (0, 1, "0", "1"):
        return {"__raw_text__": "error:202|请重新选择勋章可见性。"}
    return _save_profile("Friend/setMedalIsVisible",
                         lambda d, fi: fi.update(medal_is_visible=str(int(vis))))


# ================================================================ M31 剩余端点收口
# 这六个端点客户端一直在调（requests.log 计数：Sangvis/gashaRecover 51、
# Vehicle/taskInfo 16、Vehicle/teamUp 1、Giftbox/checkOverTime 8、Index/rank 1、
# Gun/likeList 3），但 handlers.py 里从来没注册 → 全部落到未注册兜底
# `{"gfserver_unhandled": …}`。那是**诊断载荷**，客户端会当数据取键（Friend/mall
# 的 NRE 就是这么来的）。下面按「有反汇编证据的照证据、没有的铺多别名空壳」的口径
# 收口，语义都取「本地移植里没有这份数据」的合法答案。

@handler("Sangvis/gashaRecover")
def sangvis_gasha_recover(uid, req):
    """铁血捕获的「恢复」回包（实抓请求 {"common_only":1}，51 次）。

    没有抓包样本、也没定位到请求类（URL 字面量只出现在 RequestUrls::.cctor）→
    按同族的 `Sangvis/gasha`（有真实样本 schema：event_info/item_info/
    sangvis_gasha_list 三键）回同一份结构；语义 = 当前捕获状态（=「已恢复、
    内容不变」），比未注册兜底安全得多。"""
    return sangvis_gasha(uid, req)


@handler("Index/crashLog")
def index_crash_log(uid, req):
    """客户端崩溃上报（r25 实机 4 次落到未注册兜底）。

    客户端只上报 context，不依赖响应内容；回空对象 ack，避免
    `{"gfserver_unhandled": …}` 诊断载荷污染日志/触发客户端再处理。
    """
    return {}


@handler("Index/downloadSuccess")
def index_download_success(uid, req):
    """热更资源下载成功回执（r25 实机 2 次落到未注册兜底）。

    请求体是资源 hash（可能不是 JSON 对象）；客户端不读响应数据，回
    空对象 ack 即可。
    """
    return {}


@handler("Index/rank")
def index_rank(uid, req):
    """排行榜（实抓请求 {"type":1,"index":0,"length":20,"sub_type":"0","condition":0}）。

    键名来自 RankingListUIController::AnalysisRankData 的反汇编字面量
    （VA 0x3abacec 起，lit_slot --scan 实证）：`rank_list`（行数组，行内
    rank/num/score/duration/last_time/user_info/server_name/reload_ratio/trial）、
    `count`、`rank_count`、`ranking_onlist_number`、`refresh_time`、`user_info`。
    本地移植没有别人的成绩 → 空榜合法；`user_info` 给自己的零成绩行，免得 UI 取键
    空引用（照 Friend/* 那次的教训）。"""
    d = l1()
    fi = d.get("user_friend_info", {}) or {}
    ui = d.get("user_info", {}) or {}
    me = {"user_id": str(ui.get("user_id") or fi.get("f_userid") or uid or ""),
          "name": fi.get("name", ""), "lv": fi.get("lv", "1"),
          "rank": 0, "score": 0, "num": 0, "last_time": 0}
    return {"rank_list": [], "count": 0, "rank_count": 0,
            "ranking_onlist_number": 0,
            "refresh_time": int(state.now()) + 7 * 86400,
            "user_info": me, "rank_info": me}


@handler("Gun/likeList")
def gun_like_list(uid, req):
    """人形「喜好」表（实抓请求 = 一个版本 hash 字面量，3 次）。

    反汇编 RequestGunLikeList::SuccessJsonHandleData（meta 95304）：整段只在
    `json.Contains("rank")` 成立时才做后续解析；不成立就整段跳过。字符面量里
    另有 Available/user_like/gun_like/gun_tag_like，但它们出现在**无条件**的
    「拼字符串」块里（il2cpp_string_new + Concat → 写静态字段），不是响应键。
    本地移植没有玩家喜好数据 → 回空对象（= 版本一致、不刷新），与未注册兜底在客户端
    侧等价，但不再回诊断载荷；真要做需要先把 rank 那支的 schema 逆向出来。"""
    return {}


@handler("Gun/like")
def gun_like(uid, req):
    """人形点赞（实抓 {"gun_id":9,"like":true}，图鉴→人形详情页底部 👍 按钮）。

    客户端 `RequestLikeGun::SuccessHandleData`(VA 0x2e9ec18) 反汇编：
      · 先 `ConnectionController::CheckONE(www.text)`，不通过就整段 return
        ——界面不刷新，且这条失败会走通用错误弹窗（用户看到的现象）；
      · 通过后只用**请求对象自身**的 gun_id/like 走本地逻辑（GunLikeLog
        打点 + 列表刷新），**响应不承载任何数据**。
    所以口径与 Gun/exchangeTeam 相同：明文 AuthCode 载荷 `[]`
    （gfserver.py PLAIN_ACK_ROUTES 里也必须有 "Gun/like"，否则会被包成
    '#'+gzip 信封，解出来不是 "[]"）。
    点赞状态由客户端本地即时切换；本地移植不做榜单，Gun/likeList 仍回空对象。
    """
    # 任务进度：5188 identity=16「点赞5个其他玩家的宿舍」（type=like）的官方
    # 文案是**其他玩家宿舍**，对应 Friend/praise（social.py::_friend_claim 的
    # praise 成功分支），不是图鉴人形详情页的 Gun/like 👍。响应形状不变，仍回明文 []。
    return []


@handler("Vehicle/taskInfo")
def vehicle_task_info(uid, req):
    """机甲（载具）解锁任务信息（实抓请求 `{}`，body=2B，mission_bodies.log:12232
    @10:39:00 起多次）。

    契约「批次2-9附」定案：客户端**只读一个键** `vehicle_unlock_task_info`
    （keyscan 96010 / RequestVehicleUnlockTask::SuccessJsonHandleData
    VA 0x237a5c8：0x237a670 get_Item('vehicle_unlock_task_info') → 0x237a6f0
    get_Count() → 0x237a704 get_Keys()），因此它必须是 **JSON 对象**
    （get_Keys 只对 Object 成立），对象内每个 value 还必须是 **String**
    （0x237a8b8 get_String → Contains('-') → 按 ','/'-' 拆两个 int → Dictionary.Add）。

    旧实现只回了 task_list/vehicle_task_list/list/task_info/info/vehicle_task
    六个别名键、**没有 vehicle_unlock_task_info** → 客户端
    `json["vehicle_unlock_task_info"]` 拿到未初始化 JsonData，对它调 .Count
    抛 `InvalidOperationException: The JsonData instance has to be initialized
    first`（crashlog:3420-3435 实证）。修法就是补这个键，回**空对象**即可：
    get_Count() 得 0 → 0x237a6f4 `cmp w0,#1 / b.lt` 直接跳过整个键循环，且空
    字典在 Count 判定之前已写进单例（0x237a6e0 `str x19,[x21,#0x138]`）。
    语义 = 「本服没有载具解锁任务进度」；对象的键值语义未证实（见本批 blocked），
    故不编数据，只给合法空对象。旧的别名键保留无害（客户端不读的键会被忽略）。
    """
    return {"vehicle_unlock_task_info": {},
            "task_list": [], "vehicle_task_list": [], "list": [],
            "task_info": {}, "info": {}, "vehicle_task": {}}


@handler("Vehicle/teamUp")
def vehicle_team_up(uid, req):
    """机甲编队组装（写端点。实抓请求含 vehicle_id/component_list/
    common_component_list，1 次）。

    没有样本 → **不落账**（瞎写 vehicle 数据会把机甲页搞坏），只回空编队表
    （多别名），语义 =「本次没有产出新的编队数据」。真要做需要先把 9270
    VehicleTeam 的字段口径逆向出来。"""
    return {"vehicle_team_list": [], "team_list": [], "list": [],
            "vehicle_teams": {}, "team_info": {}}


# ================================================================ 预设与纪录（2026-10-24，实抓+反汇编定案）
# 编成页「纪录」族 6 个端点。实抓（requests.log:165817/165876/165885，
# mission_bodies.log:18844 起）+ 运行时反汇编（tools/keyscan.py，PID 14449）：
#   · Gun/presetToTeam ← RequestApplyTeamRecord::Request（meta 94873 /
#     VA 0x27d7910）：读 team_id/preset_no/guns{gun_with_user_id,position}，
#     与实抓体逐字段一致 ⇒ Request 方法读的 JsonData 就是 POST 体；
#   · Sangvis/presetToTeam ← RequestGunApplySangvisTeamRecord::Request
#     （94876 / 0x2e97d0c）：读 team_id + team_set{sangvis_with_user_id,
#     position}，**无 preset_no** ⇒ 请求体与 Sangvis/teamSangvis 同形；
#   · Equip/preset ← CommonEquipmentRecord::RequestSaveEquipRecord::Request
#     （56300 / 0x2be688c）：读 gun_with_user_id/preset_no/equips{equip1..3}，
#     值是装备实例 id（int，0=空槽），与实抓体一致；
#   · Equip/presetList ← RequestGunEquipPresetInfo（95760/95761，
#     Request 0x2e98c4c / SuccessJsonHandleData 0x2e98df8）：响应每行读
#     gun_with_user_id / preset_no / equip1..3（'equip' 字面量 + 序号拼键），
#     ask 定案：equipN 是 "<实例id>-<equip_id>" 串、按 '-' Split 后
#     Int64/Int32.Parse，三键必须齐全可解析。
# 响应口径（实机实证族例 Gun/teamGun / Sangvis/teamSangvis / Equip/gunEquip）：
#   preset/presetToTeam 四个保存型端点 = **明文 ack []**（已登记
#   gfserver.PLAIN_ACK_ROUTES）；presetList 是唯一要回**JSON 数组**的
#   （不进 PLAIN_ACK_ROUTES）。crashlog.txt:12133 实证 presetList 未注册时
#   客户端报 "Instance of JsonData is not a dictionary"（把兜底对象当数组读）。
# L1 落点：
#   · gun_preset_info（官方键，samples.json Index/index 实证）：行
#     {user_id, preset_no, gun:{槽:"7段'-'串"}}。现存 3 行 user_id=2184747
#     是样本账号残留（本服 L1 user_info.id=9900001），保存时按 preset_no
#     整体覆盖（不分会是谁的旧行），统一写当前 uid 规范化；
#   · sangvis_preset_info（新键，官方 L1/客户端字面量表都没有铁血预设键，
#     客户端也没有解析它的代码——纯本地移植留档）；行形同 gun_preset_info，
#     预设 dict 键名按请求原样（sangvis/team_set/guns 兼容）；
#   · equip_preset_info（新键）：行 {user_id, gun_with_user_id, preset_no,
#     equips:{equip1,equip2,equip3}}（存装备实例 id，0=空槽）；
#     presetList 响应用 equip_with_user_info[id].equip_id 拼 "<id>-<equip_id>"。


def _preset_uid(d, uid):
    """当前玩家 uid：以 L1 user_info.id 为准（dispatch 的 form uid 兜底）。"""
    return str(state.ui(d).get("id") or uid or "")


def _preset_slot_key(slot):
    """预设槽键归一：gun1..gun5 / 1..5 → '1'..'5'；其它回 None。

    客户端保存 Gun/preset 时发 gun1..gun5；Index/index 重登后按数字键
    "1".."5" 解析（官方 L1 样本也是数字键）。保存/登录修正统一走这里。
    """
    s = str(slot).strip()
    if s.lower().startswith("gun"):
        s = s[3:]
    try:
        n = int(s)
    except (TypeError, ValueError):
        return None
    return str(n) if 1 <= n <= 5 else None


def _gun_preset_rows_need_fix(d):
    """gun_preset_info 里是否仍有 gunN 键/非字符串值（不做修改）。"""
    for row in d.get("gun_preset_info") or []:
        if not isinstance(row, dict):
            continue
        guns = row.get("gun")
        if not isinstance(guns, dict):
            continue
        for slot, val in guns.items():
            key = _preset_slot_key(slot)
            if key is None or key != str(slot) or not isinstance(val, str):
                return True
    return False


def _normalize_gun_preset_rows(d):
    """把 gun_preset_info 的槽键归一为数字键，返回改动行数。"""
    changed = 0
    for row in d.get("gun_preset_info") or []:
        if not isinstance(row, dict):
            continue
        guns = row.get("gun")
        if not isinstance(guns, dict):
            continue
        new = {}
        for slot, val in guns.items():
            key = _preset_slot_key(slot)
            if key is None:
                continue
            new[key] = val if isinstance(val, str) else str(val)
        if new != guns:
            row["gun"] = new
            changed += 1
    return changed


def settle_gun_presets_now():
    """登录路径的一次性修正：旧 gunN 键行归一为数字键（无需改就不写盘）。"""
    if not _gun_preset_rows_need_fix(l1()):
        return 0
    return state.mutate(
        _normalize_gun_preset_rows,
        "settleGunPresets: gun_preset_info 槽键 gunN→数字归一")


@handler("Gun/preset")
def gun_preset(uid, req):
    """保存人形编队预设（编成→纪录→保存，RequestSaveGunRecord）。

    请求（ask 定案，客户端已拼好 7 段 '-' 串）：{"preset_no":N,"guns":{...}}；
    'gun'/'team_set' 键名兼容（反汇编 RequestSaveGunRecord meta 55365 读
    'preset_no'+'guns'，另见 'gun' 字面量；一律收下）。响应明文 ack []。
    """
    try:
        preset_no = str(int(req.get("preset_no") or 0))
    except (TypeError, ValueError):
        preset_no = "0"
    slots = req.get("guns")
    if not isinstance(slots, dict):
        slots = req.get("gun")
    if not isinstance(slots, dict):
        slots = {}
    gun = {}
    for slot, val in slots.items():
        if isinstance(val, dict):
            continue                      # 形状不对的槽不落库（防脏数据）
        key = _preset_slot_key(slot)
        if key is None:
            continue                      # 只收 1..5 槽；gun1..gun5 归数字键
        gun[key] = str(val)

    def apply(d):
        rows = d.get("gun_preset_info")
        if not isinstance(rows, list):
            rows = d["gun_preset_info"] = []
        me = _preset_uid(d, uid)
        rows[:] = [r for r in rows
                   if str(r.get("preset_no") or "") != preset_no]
        rows.append({"user_id": me, "preset_no": preset_no, "gun": gun})
        return len(gun)

    n = state.mutate(apply, "Gun/preset no=%s slots=%d" % (preset_no, len(gun)))
    state.log_note("Gun/preset no=%s 落库 %d 槽（含同号旧行清除，uid 归一）"
                   % (preset_no, n))
    return []


@handler("Gun/presetToTeam")
def gun_preset_to_team(uid, req):
    """运用人形预设到梯队（编成→纪录→运用，RequestApplyTeamRecord）。

    实抓（requests.log:165817）：
      {"team_id":3,"preset_no":2,"guns":{"1":{"gun_with_user_id":0,"position":0},
       "2":{"gun_with_user_id":207741315,"position":14},…}}
    除明文 ack 外把 guns 落到 gun_with_user_info（team_id/location/position），
    跨重登生效——与 Gun/teamGun 同为「整表提交」：新表成员写入；
    原在本队但不在新表的枪 team_id/location 归 0（position 保留）。
    """
    try:
        team_id = int(req.get("team_id") or 0)
    except (TypeError, ValueError):
        team_id = 0
    slots = req.get("guns")
    if not isinstance(slots, dict):
        slots = req.get("team_set")
    if not isinstance(slots, dict):
        slots = {}
    want = {}
    for slot, val in slots.items():
        if not isinstance(val, dict):
            continue
        try:
            gid = int(val.get("gun_with_user_id") or 0)
            slot = int(slot)
            pos = int(val.get("position") or 0)
        except (TypeError, ValueError):
            continue
        if gid and 1 <= slot <= 5:
            want[str(gid)] = (slot, pos)

    def apply(d):
        moved = 0
        for g in d.get("gun_with_user_info") or []:
            gid = str(g.get("id"))
            if gid in want:
                slot, pos = want[gid]
                g["team_id"] = str(team_id)
                g["location"] = str(slot)
                if pos:
                    g["position"] = str(pos)
                moved += 1
            elif str(g.get("team_id") or 0) == str(team_id):
                g["team_id"] = "0"
                g["location"] = "0"
                moved += 1
        return moved

    n = state.mutate(apply, "Gun/presetToTeam team=%s no=%s members=%d"
                     % (team_id, req.get("preset_no"), len(want)))
    if want:
        state.log_note("Gun/presetToTeam team=%s 落队 %d 人（in=%s 清=%d）"
                       % (team_id, n, sorted(want), n - len(want)))
    return []


@handler("Sangvis/preset")
def sangvis_preset(uid, req):
    """保存铁血编队预设（RequestSaveSangvisRecord）。

    反汇编（meta 55367 / 0x2dd554c）：读 'preset_no'+'team_set'，'-' 拼
    7 段、空槽默认 '0-0-0-0-0-0-0'，另有 'sangvis' 字面量 ⇒ 请求预设 dict
    可能叫 sangvis/team_set/guns，一律收下按原样落库。L1 无铁血预设键
    （官方 L1/客户端字面量表均无），新键 sangvis_preset_info 留档。
    响应明文 ack []。
    """
    try:
        preset_no = str(int(req.get("preset_no") or 0))
    except (TypeError, ValueError):
        preset_no = "0"
    slots = None
    for key in ("sangvis", "team_set", "guns", "gun"):
        if isinstance(req.get(key), dict):
            slots = req[key]
            break
    if slots is None:
        slots = {}
    sangvis = {}
    for slot, val in slots.items():
        if isinstance(val, dict):
            sangvis[str(slot)] = {
                "sangvis_with_user_id":
                    str(val.get("sangvis_with_user_id")
                        or val.get("gun_with_user_id") or 0),
                "position": str(val.get("position") or 0)}
        else:
            sangvis[str(slot)] = str(val)

    def apply(d):
        rows = d.get("sangvis_preset_info")
        if not isinstance(rows, list):
            rows = d["sangvis_preset_info"] = []
        me = _preset_uid(d, uid)
        rows[:] = [r for r in rows
                   if str(r.get("preset_no") or "") != preset_no]
        rows.append({"user_id": me, "preset_no": preset_no,
                     "sangvis": sangvis})
        return len(sangvis)

    n = state.mutate(apply,
                     "Sangvis/preset no=%s slots=%d" % (preset_no, len(sangvis)))
    state.log_note("Sangvis/preset no=%s 落库 %d 槽" % (preset_no, n))
    return []


@handler("Sangvis/presetToTeam")
def sangvis_preset_to_team(uid, req):
    """运用铁血预设到梯队（RequestGunApplySangvisTeamRecord）。

    反汇编（meta 94876 / 0x2e97d0c）：请求体 = team_id + team_set
    {槽:{sangvis_with_user_id,position}}（无 preset_no），与
    Sangvis/teamSangvis 同形 ⇒ 同口径整表替换 sangvis_team_with_user_info
    行的 info（铁血人形无独立 team_id 字段，队伍归属只在这张表）。
    响应明文 ack []。
    """
    tid = str(req.get("team_id") or "")
    slots = req.get("team_set")
    if not isinstance(slots, dict):
        slots = req.get("guns")
    if not isinstance(slots, dict):
        slots = {}
    info = {}
    for slot, val in slots.items():
        val = val if isinstance(val, dict) else {}
        info[str(slot)] = {
            "sangvis_with_user_id":
                str(val.get("sangvis_with_user_id")
                    or val.get("gun_with_user_id") or "0"),
            "position": str(val.get("position") or "0")}

    def apply(d):
        if not tid or not info:
            return 0
        for row in d.get("sangvis_team_with_user_info") or []:
            if str(row.get("team_id") or "") != tid:
                continue
            row["info"] = info
            return 1
        return 0

    n = state.mutate(apply, "Sangvis/presetToTeam team=%s slots=%d"
                     % (tid, len(info)))
    if n:
        state.log_note("Sangvis/presetToTeam team=%s -> 已落 L1（%d 槽）"
                       % (tid, len(info)))
    else:
        state.log_note("Sangvis/presetToTeam team=%s 无匹配行（未落库）" % tid)
    return []


# ------------------------------------------------------------------ 路由覆盖补齐
#
# 2026-11-19 用 tools/route_audit.py 做四方差集（静态表 511 条 × PC 抓包 ×
# 设备请求日志 × @handler 注册表），查出「客户端真打过、服务端没有」的端点。
# 这一段集中放在文件末尾而不是插回各模块段：同一时间有工作流在改本文件中
# 上部（格纳库/制造/任务），末尾追加能避免编辑冲突；后续整理再按模块搬迁。
#
# 响应信封的判定依据是客户端回调方法名（运行时 dump 反汇编实证的规律）：
#   SuccessHandleData       → WWW::get_text → CheckONE，必须**明文** `[]`/'1'
#   SuccessJsonHandleData   → 走 #+gzip 加密 JSON 信封
# 判错必弹「程序运行错误」。


@handler("Mission/quickFixGun")
def mission_quick_fix_gun(uid, req):
    """战役内快速修复。

    客户端 RequestFixGun::SuccessHandleData（midx 109626）= get_text → CheckONE，
    **明文 ack**，与 Gun/fixGuns 同族（见 handlers.py 的 fixGuns 长注释）。
    请求体未实抓：按三种可能形态取 id（gun_with_user_id / gun_id / gun_ids /
    fix_guns），统一折算成 fixGuns 的 {if_quick:1, fix_guns:{id:1}} 复用同一
    套落账——立即满血 + 扣 1 张快速修复契约，避免两处口径漂移。
    """
    ids = []
    for key in ("gun_with_user_id", "gun_id", "gun_ids"):
        v = req.get(key)
        if isinstance(v, list):
            ids.extend(str(x) for x in v)
        elif v not in (None, ""):
            ids.append(str(v))
    fg = req.get("fix_guns")
    if isinstance(fg, dict):
        ids.extend(str(k) for k in fg)
    elif isinstance(fg, list):
        ids.extend(str(x) for x in fg)
    ids = [x for x in ids if x and x != "0"]
    if not ids:
        state.log_note("Mission/quickFixGun 无 gun id（req=%r）" % (req,))
        return []
    return gun_fix_guns(uid, {"if_quick": 1,
                              "fix_guns": {x: 1 for x in ids}})


@handler("Explore/career")
def explore_career(uid, req):
    """探索履历。RequestExploreCareer::SuccessHandleData（midx 109545，
    VA 0x35aa300，0x90 字节，keyscan 无键）→ 明文 ack。
    服务端没有履历表，回 [] 只保证不弹错误；若后续确认客户端要读数，
    再按探索记录补形状。"""
    return []


@handler("Manual/view")
def manual_view(uid, req):
    """手册查看。RequestManualView::SuccessHandleData（midx 109864）→ 明文 ack。"""
    return []


@handler("Manual/Read")
def manual_read(uid, req):
    """手册条目已读上报（GriffinEntryManualController.RequestSetReadHandler，
    midx 89114，VA 0x5d4fff8，0x90 字节，无键字面量）→ 明文 ack。
    已读清单由 Manual/ReadList 提供（目前恒空）；这里保持幂等不落账，
    与 ReadList 口径一致。"""
    return []


@handler("Equip/retire")
def equip_retire(uid, req):
    """装备解体。

    客户端 FactoryEquipmentRetireController.RequestRetireEquipment(Handle)
    （midx 75008/75009，Handle 是普通回调，不是 SuccessJsonHandleData）；
    同族 Gun/retireGun 的 Handle 走 get_text → CheckONE 已实机实证，装备按
    同口径回**明文** `[]`。

    请求形态（未实抓）：裸数组 [实例 id,...] 或 {"equip_ids":[...]}。
    返还：5038 列 28-31 = 四资源量（rank2 [1,0,1,0] → rank5 [4,0,3,2]，
    见 server/data/stc/5038.json 实测分布）。锁定/在队装备跳过并留痕。
    """
    raw = req if isinstance(req, list) else (
        req.get("equip_ids") or req.get("equip_with_user_id") or [])
    if isinstance(raw, dict):
        raw = list(raw.keys())
    elif not isinstance(raw, list):
        raw = [raw] if raw else []
    keys = []
    for x in raw:
        k = str(x.get("equip_with_user_id") if isinstance(x, dict) else x)
        if k and k not in ("", "0") and k not in keys:
            keys.append(k)

    def apply(d):
        equips = d.get("equip_with_user_info") or {}
        if not isinstance(equips, dict):
            return "no-table"
        refund = {}
        removed = 0
        for k in keys:
            row = equips.get(k)
            if not isinstance(row, dict):
                continue
            if str(row.get("is_locked") or "0") == "1":
                state.log_note("Equip/retire 跳过锁定 %s" % k)
                continue
            if str(row.get("team_id") or "0") not in ("", "0"):
                state.log_note("Equip/retire 跳过在队 %s" % k)
                continue
            eqid = row.get("equip_id")
            try:
                src = _equip_5038_row(int(eqid))
            except (TypeError, ValueError):
                src = None
            if src is not None:
                for idx, key in zip((28, 29, 30, 31),
                                    ("mp", "ammo", "mre", "part")):
                    try:
                        n = int(src[idx] or 0)
                    except (IndexError, TypeError, ValueError):
                        n = 0
                    if n:
                        refund[key] = refund.get(key, 0) + n
            del equips[k]
            removed += 1
        if refund:
            state.add_wallet(d, **refund)
        if removed:
            # 任务进度：5188 identity=8「资源回收 N 次」（type=recycle, count=3）。
            # 与 Gun/retireGun 同键；装备解体也算资源回收。
            _quest_tick(d, "recycle", n=removed)
        return "removed=%d %s" % (removed, refund)

    res = state.mutate(apply, "Equip/retire %s" % keys)
    state.log_note("Equip/retire -> %s" % res)
    return []


@handler("Fetter/index")
def fetter_index(uid, req):
    """羁绊首页。客户端 RequestFetterBaseInfo::SuccessJsonHandleData
    （midx 109600，meta 95703）解析响应；keyscan/lit_slot 在该方法里扫不到
    任何 adrp+ldr 键名字面量（2026-11-19），说明它按包含式取键或只走
    同族数据。直接复用 Fetter/orgInfo 的六键返回：多回 org_* 三个键对首页
    无害（客户端 Contains 缺省跳过），少回会被 get_Item 拿到 null。"""
    return fetter_org_info(uid, req)


@handler("Fetter/milestone")
def fetter_milestone(uid, req):
    """羁绊里程碑总览。

    信封：标准 #+gzip JSON（客户端 RequestFetterMilestone::SuccessJsonHandleData
    midx 109606 / meta 95706，方法名以 SuccessJsonHandleData 结尾）。
    请求键：无。keyscan 109606 --all 只输出 '== method 109606 va=0x35b0b34
    size=0xa8'，GF_META=memfix lit_slot --scan 109606 只打印
    'relocs in usage range: 249088'，零键名字面量；_dis_va.py 该 VA 整段
    udf（静态代码被清零），无法反汇编。UI 侧 76080/76079/76055 同样零字面量。
    响应键：**零键证据**。沿用 Fetter/index（handlers.py:36729-36736）在完全
    相同处境下的做法——复用 Fetter/orgInfo 的六键返回（handlers.py:4398-4407）：
    客户端按 Contains 取键，多回同族键无害，少键才会 get_Item 拿到 null。
    额外把 L1 fetter_with_user 行内**已有**的 milestone / milestone_reward
    原样直出（.tmp/dev/l1.json 三行分别是 '270'/'80'/'130' 与
    '0,0,0,0,0'），不构造任何 L1 里没有的值。顶层 milestone/milestone_reward
    的键名与容器形状未实证（见 open），只是给客户端一个可见入口。
    """
    resp = fetter_org_info(uid, req)
    rows = [r for r in _rows_of(l1(), "fetter_with_user") if isinstance(r, dict)]
    resp["milestone"] = [{"fetter_id": r.get("fetter_id"),
                          "milestone": r.get("milestone")} for r in rows]
    resp["milestone_reward"] = [{"fetter_id": r.get("fetter_id"),
                                 "milestone_reward": r.get("milestone_reward")}
                                for r in rows]
    return resp


@handler("Fetter/readStory")
def fetter_read_story(uid, req):
    """羁绊剧情阅读。

    客户端 RequestFetterReadStory::SuccessJsonHandleData（midx 109610，
    VA 0x35b0dd4，0xa8 字节）在 keyscan 下零键 → 不解析响应体，回 `{}` 即可。
    已读记录按设备 l1 实证形状写 fetter_story_with_user：
        {"id": <实例 id>, "user_id": <uid>, "fetter_story_id": <剧情 id>}
    重复阅读幂等（同 fetter_story_id 已存在就只回 ack）。
    """
    sid = str(req.get("fetter_story_id") or req.get("story_id") or "")
    if not sid:
        return {}
    uid_s = str(state.ui(state.load()).get("id") or "")

    def apply(d):
        rows = d.setdefault("fetter_story_with_user", [])
        if not isinstance(rows, list):
            rows = d["fetter_story_with_user"] = []
        for r in rows:
            if isinstance(r, dict) and str(r.get("fetter_story_id")) == sid:
                return "exists"
        best = 0
        for r in rows:
            try:
                best = max(best, int(r.get("id") or 0))
            except (TypeError, ValueError, AttributeError):
                continue
        rows.append({"id": str(best + 1), "user_id": uid_s,
                     "fetter_story_id": sid})
        return "added"

    res = state.mutate(apply, "Fetter/readStory story=%s" % sid)
    state.log_note("Fetter/readStory %s -> %s" % (sid, res))
    return {}


@handler("Gun/developLog")
def gun_develop_log(uid, req):
    """人形制造日志。

    **响应根必须是数组**（客户端对根做 foreach；回对象会在 LitJson 迭代处
    抛「Instance of JsonData is not a dictionary」→ 制造记录面板卡死）。
    本地移植没有存制造日志（历史出货只在客户端会话内可见），回空数组保证
    「打开记录不弹错」；要显示历史需要在制造成功时落一份日志表。
    """
    return []


@handler("Manual/counter")
def manual_counter(uid, req):
    """手册计数（RequestManualCounter::SuccessJsonHandleData midx 109858，
    VA 0x31bc7b0 附近，lit_slot 扫描无键字面量）→ 不解析响应体，回 `{}`。"""
    return {}


@handler("Dorm/receive_favor")
def dorm_receive_favor(uid, req):
    """宿舍点击收好感（与 Dorm/receiveSangvisFavor 成对）。

    增量 = game_config favor_click = 2500（server/data/stc/game_config_info.json
    实测）；L1 gun_with_user_info 里 can_click 是当日可点次数（设备样本：
    328 把 = 0、33 把 = 1），收完置 0。封顶走 _favor_add 的
    favor_toplimit（誓约后 2000000，见该函数注释）。
    响应按宿舍族口径 {"status": 1}（Dorm/giftToGun 同形）；
    请求体未实抓，id 从 gun_with_user_id / gun_id / dorm_with_user_id 三处取。
    """
    key = str(req.get("gun_with_user_id") or req.get("gun_id")
              or req.get("dorm_with_user_id") or "")
    add = _game_config_int("favor_click", 2500)

    def apply(d):
        gun = _gun_row_by_id(d, key) if key else None
        if gun is None:
            return 0
        try:
            clicks = int(gun.get("can_click") or 0)
        except (TypeError, ValueError):
            clicks = 0
        if clicks <= 0:
            return 0
        _favor_add(gun, add * clicks)
        gun["can_click"] = "0"
        # 任务进度：5188 identity=20「收集5颗爱心」（type=heart_collect,
        # count=5），官方文案「收集5颗爱心」；按实际收取的 can_click 次数记，
        # clicks<=0 的失败早退与置 0 之后都不计入。
        _quest_tick(d, "heart_collect", n=clicks)
        return add * clicks

    got = state.mutate(apply, "Dorm/receive_favor gun=%s" % key)
    if got:
        state.log_note("Dorm/receive_favor gun=%s favor+%d" % (key, got))
    return {"status": 1 if got else 0}


@handler("Equip/changeLock")
def equip_change_lock(uid, req):
    """装备锁定切换（工厂/仓库装备栏的锁图标）。

    与 Chip/changeLock（handlers.py 上方）同族：字段 equip_with_user_id /
    equip_id 二选一，切换 is_locked（"1"↔"0"）。响应回装备整表
    `_equip_result(d)`——装备界面按「整表重建 + add_list」消费，与
    Equip/eatEquip 等的返回口径一致（客户端回调无键名证据，回整表最稳）。
    """
    key = str(req.get("equip_with_user_id") or req.get("equip_id") or "")

    def apply(d):
        equips = d.get("equip_with_user_info") or {}
        if not isinstance(equips, dict):
            return "no-table"
        row = equips.get(key)
        if not isinstance(row, dict):
            return "no-row"
        row["is_locked"] = "0" if str(row.get("is_locked") or "0") == "1" else "1"
        return "locked=%s" % row["is_locked"]

    res = state.mutate(apply, "Equip/changeLock equip=%s" % key)
    state.log_note("Equip/changeLock %s -> %s" % (key, res))
    return _equip_result(state.load())


@handler("Equip/produceDevelop")
def equip_produce_develop(uid, req):
    """装备生产（**客户端不发送此端点**，保留仅为兼容）。

    2026-11-20 反汇编取证（见 docs/CLIENT_FACTORY_LOGIC.md）：客户端里
    没有任何请求类指向 `produceDevelop` —— 装备批量制造实为
    `Equip/developMulti`（`RequestBatchDevelopEquipment`，meta 94921），
    单件是 `Equip/develop`（`DevelopEquipmentController::
    RequestStartDevelopEquipment`）。设备 requests.log 里 `Equip/produceDevelop`
    出现 0 次。

    上一版按 `build_slots / recommended_formula_id / if_quick` 实现的批量
    分支来自误读的日志，已整体删除；本 handler 只做单件透传。
    """
    return start_equip_develop(uid, req)


def _quest_claim_run(uid, req, kind, claim_all=False):
    """领取 daily / weekly 一类任务。

    返回 ``(本次新领的 id 列表, 合并后的 Package, 本周期已领过的 id 列表)``。
    第三个值给响应侧用：客户端只认 ``weekly_accumulation`` 键作为「领取成功」
    信号（见 index_accomplish_daily_quest 的注释），重复请求虽然幂等不发奖，
    也必须带上该键，否则界面永远停在「可领取」。领奖成功时还会按本次实发
    10605 增量更新 quest_progress.weekly_accum（B2.3，见 _weekly_accum_apply_claim）。

    校验（表行 count 达标 + 本周期未领）与发奖都在 state.mutate 内完成：
    账本读写同一把锁，双击/并发第二次请求只会拿到空包。
    达标口径与客户端 get_IsAccomplished 一致（current_count >= condition，
    见 _quest_done_ids）；每日只认当天抽中的那几条（池里其它任务不在列表
    上，客户端不会去领）。

    claim_all=True 时领取该类**全部**已达标且未领的任务（accomplishAllQuests
    用，它的请求体是空的）；否则只领请求里点名的那些——解析不出 id 就什么
    都不发，不把「请求畸形」当成「全领」。
    """
    table_id = 5188 if kind == "daily" else 5189
    if kind == "daily":
        # 客户端真实请求键是 daily_quest_id；其余是抓包变体/兼容别名。
        keys = ("daily_quest_id", "quest_ids", "daily_ids", "id")
    else:
        keys = ("weekly_quest_id", "quest_ids", "weekly_ids", "id")
    ids = _quest_claim_ids(req, *keys)
    # 当天抽签记录在 state 锁外取：_daily_state_get 会拿 _DAILY_LOCK，
    # 而 index_refresh_daily_quest 是 _DAILY_LOCK → state._lock 的顺序，
    # 这里反过来嵌套会死锁。
    rec = _daily_state_get(uid) if kind == "daily" else None
    only_ids = ([_career_int(x) for x in (rec.get("list") or [])]
                if rec is not None else None)
    # 静态表在锁外读（_stc_zip_rows 有自己的 mtime 缓存），apply 里只做
    # 账本判定与发奖，缩短持 state 锁的时间。
    rows = {_career_int(r.get("identity")): r
            for r in _stc_zip_rows(table_id) if isinstance(r, dict)}

    def apply(_d):
        # now 在锁内取：跨日/跨周边界正好落在请求里时，账本周期判定与
        # 进度读侧必须用同一个时刻。
        now = state.now()
        # B1.1/B2.1：先对齐 quest_progress 周期（跨周会把 weekly_accum 归 0
        # 并清 item 10605）；记录发奖前 10605 计数，循环后用实际增量算 gained。
        _quest_ensure_period(_d, now)
        before_item = _weekly_accum_item_num(_d)
        ledger = _quest_ledger_load()
        pruned = _quest_ledger_prune(ledger, now)
        bucket = ledger["claimed"][kind]
        daily_prog, weekly_prog = _quest_progress_view(_d, now)
        prog = daily_prog if kind == "daily" else weekly_prog
        if kind == "weekly":
            # weekly_complete 是派生键（已达标条数），进度账本里没有它，
            # 但 Index/Quest 下发的 progress 里有（_quest_progress_out 现算）。
            # 领 8318（5189 identity 11，count=4）必须按客户端看到的那份值判，
            # 所以这里补进 prog；本函数**不**跳过该行（列表展示时才排除它，
            # 见 _weekly_block 的 skip_type）。
            prog = dict(prog)
            prog["weekly_complete"] = _quest_complete_count(
                5189, weekly_prog, skip_type="weekly_complete")
        done = set(_quest_done_ids(table_id, prog, only_ids=only_ids))
        total = _package()
        made = []
        already = []
        for qid in (sorted(done) if claim_all else ids):
            if qid in made or qid not in done:
                continue
            if str(qid) in bucket:          # 本周期已领 → 幂等跳过
                already.append(qid)
                continue
            row = rows.get(qid)
            if not row:
                continue
            # 直接入库：_grant_package 会把 furniture/equips 回写成客户端
            # 要的对象数组形态，返回值可以直接塞进响应 Quest。
            pkg = _grant_package(_d, _quest_row_package(row))
            _merge_package(total, pkg)
            made.append(qid)
            bucket[str(qid)] = {"time": int(now)}
        if made:
            # B2.3：本周活跃度 +本次实发 10605 增量（每日 8308=10605-5，
            # 每周 8309=10605-40）。必须在 _quest_ledger_save **之前**调用：
            # 首次部署没有 weekly_accum 键时，_weekly_accum_value 会按磁盘账本
            # 回推基线，若账本已先保存本次新领条目，基线会把本次再算一遍。
            gained = max(0, _weekly_accum_item_num(_d) - before_item)
            _weekly_accum_apply_claim(_d, now, gained)
        if made or pruned:
            _quest_ledger_save(ledger)
        return made, total, already

    return state.mutate(
        apply, "Index/accomplish%sQuest 领奖 ids=%d%s"
        % (kind.capitalize(), len(ids), " all" if claim_all else ""))


def _quest_claim_block(uid, kind, as_array=False):
    """领奖响应里的任务块：默认与 Index/Quest 同形（accomplish_quest_list
    是逗号串），as_array=True 时改成 **int 数组**（同一批 id）。

    同一个键在两条路径上形状不同（取证：Index/Quest 的
    DailyQuestOverallInfo::.ctor 对 accomplish_quest_list 做 get_String；
    accomplishAllQuests 的 daily/weekly 子对象走 UpdateAcomplishList，
    get_Count / get_Item(int) / get_Int 逐个 HashSet.Add），所以
    accomplishAllQuests 的两个子对象要发数组。

    数组内容直接取块里那份 CSV 拆出来的 id（即**本周期已领取全集**），
    不另算一份：HashSet.Add 幂等，发全集能让客户端集合与账本对齐，避免
    它只拿到增量而把更早领过的任务又显示成「可领取」。
    """
    d = state.load()
    day_end, week_end = _quest_period_ends(state.now())
    if kind == "daily":
        block = dict(_daily_block(d, _daily_state_get(uid), day_end))
    else:
        block = dict(_weekly_block(d, uid, week_end))
    if as_array:
        block["accomplish_quest_list"] = [
            _career_int(x) for x in
            str(block.get("accomplish_quest_list") or "").split(",")
            if _career_int(x) > 0]
    return block


@handler("Index/accomplishWeeklyQuest")
def index_accomplish_weekly_quest(uid, req):
    """每周任务领奖（RequestCompleteWeeklyQuests，symmap 23726/23727）。

    请求：Request（VA 0x27ec198）与 Daily 同一模板，只写一个属性
    {"weekly_quest_id": <int>}（0x27ec248 WritePropertyName，键字面量槽
    0x7a093a8；0x27ec26c JsonWriter::Write(int) 取 this+0x38）。这里宽解析
    （quest_ids / weekly_ids / 裸数组 / 逗号串，见 _quest_claim_ids）。

    响应：SuccessJsonHandleData（VA 0x27ec398）三个键都有 JsonData::Contains
    保护，全部可选：weekly_accumulation / battlepass_pt_item / mail_list。

    **weekly_accumulation 不是可选的**：它是客户端唯一的「领取成功」信号。
    反汇编 0x027ec434 取该键字面量槽 → 0x027ec444 Contains → 0x027ec448
    tbz 跳过；键存在才一路走到 0x027ec540 的
    WeeklyQuestOverallInfo::AddCompppleteQuest（0x34bf310），把
    weekly_quest_id 加进已领集合。缺这个键，UI 一直显示「可领取」，玩家会
    反复点（2026-11-20 实机：同一条 daily 被点 30 次、账本早已记账）。
    值取 int 新总数：_weekly_accum_value(state.load())（B2.4）。反汇编
    0x27ec434 之后客户端把响应值与本地 DailyWeeklyQuestData+0x3c 比较，
    只有变大才把差值写 request+0x3c（week_add_point）并触发
    ShowDailyWeekPointReward/界面刷新；以前恒发 0 导致差值 0 → 回调早退 →
    点了没反应（重进面板才变）。10605 是官方 weekly_accumulation 道具
    （5000 表），值 = 本周已领任务累计（每日 +5 / 每周 +40）。
    battlepass_pt_item 下发当期总值。奖励已直接入库，不发 mail_list。

    幂等：data/quest_claim_ledger.json 的 weekly 桶先查后发；账本只记
    daily/weekly，生涯仍走 data/career_claim_ledger.json（不搬、不双写）。
    """
    made, pkg, already = _quest_claim_run(uid, req, "weekly")
    if made:
        state.log_note("任务奖励直发 weekly quest_ids=%s" % (made,))
    resp = {"Quest": pkg,
            "weekly": _quest_claim_block(uid, "weekly"),
            "accomplish_quest_list": [int(x) for x in made]}
    if made or already:
        d = state.load()
        resp["weekly_accumulation"] = int(_weekly_accum_value(d))
        resp["battlepass_pt_item"] = _bp_pt_view(d)
    return resp


@handler("Index/accomplishDailyQuest")
def index_accomplish_daily_quest(uid, req):
    """每日任务领奖（RequestCompleteDailyQuests，symmap 23720/23721）。

    请求：Request（VA 0x27eb650）只写一个属性 {"daily_quest_id": <int>}
    （0x27eb700 WritePropertyName，键字面量槽 0x7a50d60；0x27eb724
    JsonWriter::Write(int) 取 this+0x38）。宽解析同 _quest_claim_ids。

    响应：SuccessJsonHandleData（VA 0x27eb850）三个键都有 Contains 保护：
    weekly_accumulation / battlepass_pt_item / mail_list。解析路径与 Weekly
    逐字相同，只有 VA 不同。

    **weekly_accumulation 必须发**：0x027eb8f8 取该键槽 → 0x027eb8fc
    Contains → 0x027eb900 tbz w0,#0 跳过整段；键存在才执行到
    0x027eb9c8..0x027eb9f8：
      DailyWeeklyQuestData::get_Instance → +0x10 的 DailyQuestOverallInfo
      → AddComppleteQuest(this+0x38 = daily_quest_id)（0x2ec0528）
    这是客户端把任务从「可领取」改成「已领取」的唯一路径。缺键时服务端
    已经发过奖、账本也记了，界面却毫无变化，玩家只能反复点（2026-11-20
    实机：daily 19 被点 30 次，每次 200 / 849B）。
    值取 int 新总数：int(_weekly_accum_value(state.load()))（B2.4，与 Weekly
    同口径）。客户端拿它与本地 +0x3c 比较，变大才把差值写 request+0x3c
    （week_add_point）并触发 ShowDailyWeekPointReward；以前恒发 0，差值 0
    导致回调早退、界面不刷新（2026-12-15 设备实证点领后 UI 不动）。
    battlepass_pt_item 下发当期总值。奖励已直接入库，不发 mail_list。

    每日奖励与周期：5188 行奖励列当前全 0，奖励实际在 prize_id=8308 指向的
    5079 行（item_ids 10605-5,10606-5），由 _quest_row_package 一并展开。
    账本按「北京自然日」判周期：同一条任务次日可再领，当日重复请求回空包
    （但仍带 weekly_accumulation，让客户端的已领状态与服务端对齐）。
    """
    made, pkg, already = _quest_claim_run(uid, req, "daily")
    if made:
        state.log_note("任务奖励直发 daily quest_ids=%s" % (made,))
    resp = {"Quest": pkg,
            "daily": _quest_claim_block(uid, "daily"),
            "accomplish_quest_list": [int(x) for x in made]}
    if made or already:
        d = state.load()
        resp["weekly_accumulation"] = int(_weekly_accum_value(d))
        resp["battlepass_pt_item"] = _bp_pt_view(d)
    return resp


@handler("Index/accomplishAllQuests")
def index_accomplish_all_quests(uid, req):
    """日常 + 周常一键全领（RequestCompleteAllQuests，symmap 23714/23715）。

    请求体为空：Request（VA 0x27eaaa8）全文没有 JsonWriter::WriteObjectStart /
    WritePropertyName / Write，取 URL 槽 [x8,#0x3c8] 后直接 CreateConnection。

    响应是聚合包（SuccessJsonHandleData VA 0x27eabc0）：daily / weekly 两个
    **对象**（客户端各自只在其上取 accomplish_quest_list → UpdateAcomplishList
    → int 数组），另有 weekly_accumulation / battlepass_pt_item / mail_list
    （实领和重放均发当期 pt，实领时另发 int 周活跃总值，不发 mail_list）。
    顶层不展开 daily/weekly 的键：两块都有
    refresh_count / end_time / progress / accomplish_quest_list，展开会互相覆盖。

    生涯**不**并进来：生涯领奖走 Index/QuickGetQuestsResourceInMails +
    data/career_claim_ledger.json，两本账不共用，避免同一任务被两条路径
    各发一次。
    """
    made_d, pkg_d, already_d = _quest_claim_run(uid, {}, "daily", claim_all=True)
    made_w, pkg_w, already_w = _quest_claim_run(uid, {}, "weekly", claim_all=True)
    if made_d or made_w:
        state.log_note("任务奖励直发 all daily=%s weekly=%s"
                       % (made_d, made_w))
    total = _package()
    _merge_package(total, pkg_d)
    _merge_package(total, pkg_w)
    made = [int(x) for x in (made_d + made_w)]
    resp = {"Quest": total,
            "daily": _quest_claim_block(uid, "daily", as_array=True),
            "weekly": _quest_claim_block(uid, "weekly", as_array=True),
            "accomplish_quest_list": made}
    if made or already_d or already_w:
        d = state.load()
        resp["battlepass_pt_item"] = _bp_pt_view(d)
        if made:
            resp["weekly_accumulation"] = int(_weekly_accum_value(d))
    return resp


def _guide_course(doc):
    bits = doc.get("course") if isinstance(doc, dict) else None
    if not isinstance(bits, list) or not bits:
        raise ValueError("course")
    if any(type(x) not in (int, bool, str) or x not in (0, 1, "0", "1")
           for x in bits):
        raise ValueError("course bit")
    return [int(x) for x in bits]


def _sync_guide(req, route):
    """两个进度入口共用。普通同步只推进，清档/导入不经此接口。"""
    raw = req.get("guide")
    # 与 state.mutate 用同一把 RLock，拒绝和重放不触发 save。
    with state._lock:
        d = state.load()
        info = d.get("guide_info")
        if info is None:
            info = {}
        if not isinstance(info, dict):
            return ""
        cur = str(info.get("guide") or "")
        if raw is None or raw == cur:
            return cur
        try:
            doc = json.loads(cur) if cur else {}
            old = _guide_course(doc) if cur else []
            new = _guide_course(json.loads(raw) if isinstance(raw, str) else raw)
        except (ValueError, TypeError, RecursionError):
            state.log_note("%s 拒绝引导格式" % route)
            return cur

        # 3.0600 上报 221 位。仅兼容已见的初始短档和长档，保留长档尾部。
        if old and len(old) != len(new) and not (
                len(new) == 221 and len(old) in (93, 247)):
            state.log_note("%s 拒绝引导长度 %d -> %d" % (route, len(old), len(new)))
            return cur
        merged = old + [0] * max(0, len(new) - len(old))
        for i, bit in enumerate(new):
            merged[i] |= bit
        gain = sum(merged) - sum(old)
        # 按实际新增位计数，防止用回退抵消。即使只差最后一位也拒绝填满。
        if all(new) or all(merged[:221]) or gain > max(8, len(new) // 3):
            state.log_note("%s 拒绝异常整组置1 old=%d new=%d gain=%d"
                           % (route, sum(old), sum(new), gain))
            return cur
        if not gain and old:
            return cur
        doc["course"] = merged
        result = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
        info["user_id"] = info.get("user_id") or state.ui(d).get("id")
        info["guide"] = result
        d["guide_info"] = info
        state.save(d, "%s 引导新增 %d 位" % (route, gain))
        return result


@handler("Index/guide")
def index_guide(uid, req):
    """guide 为 JSON 串或对象。始终返回当前持久化的 JSON 串。"""
    return {"guide": _sync_guide(req, "Index/guide")}


# ================================================================ Index 族 28 条补齐（2026-11-19）
#
# 与上两段同理，集中追加在文件末尾：并行工作流在改本文件上部，末尾追加避免
# 编辑冲突，后续整理再按模块搬迁。
#
# 信封判据（同上段，来自运行时 dump 反汇编实证的规律）：
#   SuccessHandleData      → WWW::get_text → ConnectionController::CheckONE
#                            （0x27ab950，只认明文 "[]"/"1"）→ 必须 return []
#                            且登记 gfserver.PLAIN_ACK_ROUTES（本段不自行接线，
#                            由接线脚本统一写入，见各 docstring 末行）
#   SuccessJsonHandleData  → JsonWWWResultHandler → '#'+gzip 加密 JSON 信封
#
# 本轮实跑过的取证命令（复核用，工具在 tools/）：
#   python -I tools/keyscan.py <meta>            # 按「最近一次定义」跟踪寄存器读键
#   python -I tools/dis_one.py <meta> [--max N]  # 按 VA 反汇编方法体
#   grep -n "Index/" tools/_simrecon_requrls_map.out   # 路由 ↔ RequestUrls 静态槽
#
# 路由槽位核对（tools/_simrecon_requrls_map.out，本轮 grep 实跑输出）：
#   0xb8 buyerAge:22 / 0x120 modName:35 / 0x128 transferZone:36 /
#   0x3f8 getGunCollect:126 / 0x408 sendGift:128 / 0x448 recoverBp:136 /
#   0x478 ifNewMail:142 / 0x488 setMailLock:144 / 0x540 japanGem:167 /
#   0x550 recoverResource:169 / 0x560 setUserName:171 / 0x568 login:172 /
#   0x578 getTime:174 / 0x580 update:175 / 0x780 checkOrder:239 /
#   0x848 logCheatContent:264 / 0x870 bannerEvent:269 / 0x8d8 changeAdjutant:282 /
#   0x8f0 rankGuns:285 / 0x968 tips:300 / 0x9d8 cheat:314 /
#   0xa98 bingGetGameSign:338 / 0xc88 quickFix:400 / 0xcd0 antiIndulgenceChange:409 /
#   0xcd8 heartBeat:410 / 0xdf8 sevenAttendance:446 / 0xe38 noticeRead:454 /
#   0xf40 questionnaire:487


def _index_game_sign(uid):
    """绑定类端点的确定性凭据串（按 uid 派生，源码里没有任何密钥字面量）。

    客户端把 `game_sign` 当**不透明字符串**存下：RequestGetBindGameSign::
    SuccessJsonHandleData（0x2e8c77c）取到后只做一次虚调用（ToString）再写字段
    （见 bingGetGameSign 的 docstring），服务端不参与校验。用 sha256 而不是
    随机数，保证同一账号重启后拿到同一串，避免客户端把「绑定状态」判成过期。
    """
    raw = "gfserver-bind-%s" % (uid,)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _index_questionnaire_token(uid, qid):
    """问卷 token（确定性派生，口径同 _index_game_sign）。"""
    raw = "gfserver-questionnaire-%s-%s" % (uid, qid)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _index_has_unread_mail():
    """mail.json 里是否存在未读邮件（if_read != "1"）。

    行 schema 与 Index/getMailList（handlers.py:2461）同源：`if_read` 是
    "0"/"1" 字符串（本档 30 封实测全部为 "0"；Index/getOneMail
    handlers.py:2619 读信时置 "1"）。
    """
    for m in _client_mails(mails_content()):
        if str(m.get("if_read") or "") != "1":
            return True
    return False


def _index_quick_fix_all(d, req):
    """一键修复：把请求里点名的四类目标全部立刻修完（写 life + 摘 act 行）。

    请求键（RequestQuickFixAll.Request meta 95635 / VA 0x2817764，本轮
    keyscan 实跑）依次是 gun_with_user_ids / sangvis_with_user_ids /
    squad_with_user_ids / vehicle_ids；每个值都用 _gun_id_list
    （handlers.py:36903）归一成去重字符串列表。

    落账口径照各族的「修复完成」实现：
      · 人形：life=FIX_LIFE_FULL（handlers.py:16354）+ fix_end_time=now，
        摘 fix_act_info 行（同 _complete_fix handlers.py:16629）；
      · 铁血：同 _sangvis_fix_settle（handlers.py:34369）——life 写大数哨兵、
        摘 sangvis_with_user_id 命中的 act 行；
      · 重装部队：life 写大数哨兵（同 _squad_complete_fix handlers.py:17423），
        摘 squad_fix_act_info 行（_squad_fix_rows handlers.py:17239）；
      · 载具：life=_vehicle_full_life(row)（handlers.py:29385），摘
        vehicle_fix_act_info 行（_vehicle_fix_rows handlers.py:29396）。
    返回实际修完的目标数（仅用于日志）。
    **不扣券**：一键修复的计费口径未实证（按目标各扣 1 张快速修复契约 4、
    按次扣、还是免费），Gun/quickFix（handlers.py:16691）扣的是单槽 1 张，
    不能直接外推；宁可不扣也不错扣，实机验证后再定形。
    """
    now = state.now()
    n = 0

    gun_ids = set(_gun_id_list(req.get("gun_with_user_ids")))
    if gun_ids:
        for g in d.get("gun_with_user_info") or []:
            if str(g.get("id")) in gun_ids:
                g["life"] = str(_gun_max_hp(g))
                g["fix_end_time"] = str(now)
                n += 1
        d["fix_act_info"] = [r for r in _fix_rows(d)
                             if str(r.get("gun_with_user_id")) not in gun_ids]

    sv_ids = set(_gun_id_list(req.get("sangvis_with_user_ids")))
    if sv_ids:
        for s in d.get("sangvis_with_user_info") or []:
            if str(s.get("id")) in sv_ids:
                s["life"] = str(FIX_LIFE_FULL)
                s["fix_end_time"] = str(now)
                n += 1
        d["fix_act_info"] = [r for r in _fix_rows(d)
                             if str(r.get("sangvis_with_user_id")) not in sv_ids]

    sq_ids = set(_gun_id_list(req.get("squad_with_user_ids")))
    if sq_ids:
        for key in list(d.get("squad_with_user_info") or {}):
            row = _squad_row(d, key)
            if row is None:
                continue
            if str(row.get("id")) in sq_ids \
                    or str(row.get("squad_id")) in sq_ids:
                row["life"] = str(FIX_LIFE_FULL)
                n += 1
        d["squad_fix_act_info"] = [
            r for r in _squad_fix_rows(d)
            if str(r.get("squad_with_user_id")) not in sq_ids]

    veh_ids = set(_gun_id_list(req.get("vehicle_ids")))
    if veh_ids:
        for iid in veh_ids:
            row = _vehicle_row_by_instance(d, iid)
            if row is None:
                continue
            row["life"] = str(_vehicle_full_life(row))
            row["fix_end_time"] = str(now)
            n += 1
        d["vehicle_fix_act_info"] = [
            r for r in _vehicle_fix_rows(d)
            if str(r.get("vehicle_with_user_id")) not in veh_ids]
    return n


@handler("Index/antiIndulgenceChange")
def index_anti_indulgence_change(uid, req):
    """防沉迷信息变更。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:409 `static+0xcd0
        'Index/antiIndulgenceChange'`（本轮 grep 实跑）；
      · 请求键 is_guest/is_adult/age：RequestAntiIndulgenceChange.Request
        （meta 95696 / VA 0x27d675c），本轮 keyscan 实跑依次打出
        `JsonData/get_Item KEY 'is_guest'` → 'is_adult' → 'age'；
      · 信封：SuccessHandleData（meta 95697 / VA 0x27d6990，size 0xd8），
        keyscan 全空 → 明文 ack。
    响应键：无。
    落账：**不落库**。L1 没有防沉迷/实名相关容器（本轮实跑 l1.json 的 115
    个顶层键、user_record、user_info 均无 anti*/indulgence*/is_adult 类字段），
    请求值无处安放；写新键属于契约未实证的编造，故只记日志留档。客户端每次
    启动都会重发本请求，不落库不影响其判定。
    接线：需由接线脚本把 'Index/antiIndulgenceChange' 加进
    gfserver.PLAIN_ACK_ROUTES（gfserver.py:926）。
    """
    state.log_note("Index/antiIndulgenceChange is_guest=%r is_adult=%r age=%r"
                   "（无落账点，只回 ack）"
                   % (req.get("is_guest"), req.get("is_adult"),
                      req.get("age")))
    return []


@handler("Index/bannerEvent")
def index_banner_event(uid, req):
    """活动横幅列表。响应 = 横幅行数组，空数组 = 无横幅。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:269 `static+0x870
        'Index/bannerEvent'`（本轮 grep 实跑）；
      · 行结构：EventBannerInfo..ctor（meta 85553 / VA 0x3685ad8）keyscan 出
        id/pic/type/order/delay/start_time/end_time/extra/iftimelimit 九个
        **无 Contains 守卫**的 get_Item —— 所以响应必须是「这些行的数组」，
        且一旦给行，九键必须齐；
      · 请求体：ServerInfo::RequestEventBannerInfo（meta 111987 /
        VA 0x37fd31c）lit_slot 只见 'bannerEvent' URL 拼接片段，无 JSON 键。
    **最小安全骨架 —— 契约未实证，实机验证后再定形**：顶层容器名未知
    （契约 requiredKeys=[]），回结构合法的空数组 `[]`（= 零横幅），客户端
    Count=0 不构造任何 EventBannerInfo，不会踩九键守卫。
    实机验证点：若客户端对该路由读的是对象（如 {"banner_list": [...]}），
    空数组会走 `Instance of JsonData is not a dictionary`，届时按 crashlog 定形。
    """
    return []


@handler("Index/bingGetGameSign")
def index_bing_get_game_sign(uid, req):
    """绑定游戏凭据（B 站渠道的 game_sign）。**信封 = 标准 JSON**（'#'+gzip）。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:338 `static+0xa98
        'Index/bingGetGameSign'`（本轮 grep 实跑）；
      · 响应键 `game_sign`：RequestGetBindGameSign.SuccessJsonHandleData
        （meta 95538 / VA 0x2e8c77c），本轮 keyscan 实跑打出
        `JsonData/get_Item KEY 'game_sign'`；dis_one 实跑显示取到后
        `ldr x9,[x8,#0x158] / blr x9` 一次虚调用（ToString）再
        `str x0,[x19,#0x38]` —— 即**不透明字符串**；缺键分支
        （0x2e8c810 tbz）跳过赋值，故不补键也不崩，但契约要求回；
      · 请求体：Request（meta 95537 / VA 0x2e8c664）keyscan 无 JSON 键。
    响应：{"game_sign": <确定性派生串>}，派生口径见 _index_game_sign
    （sha256(uid)，源码内无任何凭据字面量）。
    写法参照 Index/guildGetGameSign（handlers.py:33509，同为凭据端点）。
    """
    return {"game_sign": _index_game_sign(uid)}


@handler("Index/buyerAge")
def index_buyer_age(uid, req):
    """年龄段选择（充值档的年龄门）。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:22 `static+0xb8 'Index/buyerAge'`
        （本轮 grep 实跑；该槽位也被 Squad 族注释引用，见 handlers.py:17747）；
      · 请求键 `age_step`：RequestSetAge.Request（meta 94752 / VA 0x262b108），
        本轮 keyscan 实跑打出 4 次 `JsonData/get_Item KEY 'age_step'`；
      · 信封：SuccessHandleData（meta 94753 / VA 0x262b2d4），keyscan 全空
        → 明文 ack。
    响应键：无。
    落账：**不落库**。L1 user_record 有 `spendpoint_age_id`，但它是「消费点
    年龄档 id」还是本端点写入的 age_step 未取证（本轮只 grep 到该字段名，
    未找到写入点），按契约不拿它当落账点，避免写脏消费点判据；只记日志。
    接线：需由接线脚本把 'Index/buyerAge' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    state.log_note("Index/buyerAge age_step=%r（无落账点，只回 ack）"
                   % (req.get("age_step"),))
    return []


@handler("Index/changeAdjutant")
def index_change_adjutant(uid, req):
    """看板娘（副官）配置变更。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:282 `static+0x8d8
        'Index/changeAdjutant'`（本轮 grep 实跑）；
      · 请求键 `adjutant_multi`：RequestChangeAdjutant.Request
        （meta 94892 / VA 0x27e66a4），本轮 keyscan 实跑打出 3 次
        `JsonData/get_Item KEY 'adjutant_multi'` —— 与已实现的 Index/adjutant
        （handlers.py:27099）**同一 payload**（"single|…,combined|…" 的 9 段
        竖线串）；
      · 信封：SuccessHandleData（meta 94893 / VA 0x27e6920），keyscan 全空
        → 明文 ack。
    响应键：无。
    落账：直接复用 Index/adjutant 的解析与写盘（l1.user_adjutant_multi 的
    {single, combined} 两块），两条路由同源，避免两份解析逻辑漂移。
    接线：需由接线脚本把 'Index/changeAdjutant' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    return adjutant_set(uid, req)


@handler("Index/cheat")
def index_cheat(uid, req):
    """作弊监控上报（客户端自检命中时发）。**信封 = 明文 ack（必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:314 `static+0x9d8 'Index/cheat'`
        （本轮 grep 实跑）；
      · 请求键 type/data：RequestCheatMonitoring.Request（meta 95358 /
        VA 0x27e899c），本轮 keyscan 实跑打出 `KEY 'type'` ×4 与 `KEY 'data'`；
      · 信封：SuccessHandleData（meta 95359 / VA 0x27e8bac，size 0x80），
        keyscan 全空 → 明文 ack。
    响应键：无。
    落账：只记日志（上报类不改玩家数据，同 Index/crashLog handlers.py:30177
    的口径）。明文 ack 是硬约束：回 '#'+gzip 会 CheckONE 失败弹
    「程序运行错误」。
    接线：需由接线脚本把 'Index/cheat' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    state.log_note("Index/cheat type=%r data=%r"
                   % (req.get("type"), str(req.get("data"))[:200]))
    return []


@handler("Index/checkOrder")
def index_check_order(uid, req):
    """订单查询（充值回调前的状态核对）。**信封 = 明文 ack（必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:239 `static+0x780
        'Index/checkOrder'`（本轮 grep 实跑）；
      · 请求键 `order_id`：RequestCheckOrder.Request（meta 94838 /
        VA 0x27e8cec），本轮 keyscan 实跑打出 2 次
        `JsonData/get_Item KEY 'order_id'`；
      · 信封：SuccessHandleData（meta 94839 / VA 0x27e8f1c），keyscan 全空
        → 明文 ack。
    响应键：无。
    落账：只记日志。本地移植没有订单库（products.json 只是货架静态表），无从
    核对；客户端只 CheckONE、不读响应体。
    接线：需由接线脚本把 'Index/checkOrder' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    state.log_note("Index/checkOrder order_id=%r" % (req.get("order_id"),))
    return []


@handler("Index/getGunCollect")
def index_get_gun_collect(uid, req):
    """人形图鉴收集列表。**最小安全骨架 —— 契约未实证，实机验证后再定形**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:126 `static+0x3f8
        'Index/getGunCollect'`（本轮 grep 实跑）；
      · 未定位请求类：findmethod IllustratedList / RequestGunCollect 均 0 命中；
      · 字面量 gun_collect_info / gun_collect 存在，故响应**很可能**含
        gun_collect_info 键，但无类可证 → 按契约不硬编码键名。
    响应：结构合法的空对象 `{}`。**不编造字段值**。
    真相源已就位：L1 user_info.gun_collect（GUN_COLLECT_KEY handlers.py:11367，
    _gun_collect_ids handlers.py:11370，登录链 settle_gun_collect_now 维护），
    等拿到类/字面量证据后再按真实键名输出（大概率是 {gun_collect_info: [id…]}）。
    """
    state.log_note("Index/getGunCollect 请求（响应键名未取证，只回 {}）")
    return {}


@handler("Index/getTime")
def index_get_time(uid, req):
    """服务器时间。**最小安全骨架 —— 契约未实证，实机验证后再定形**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:174 `static+0x578 'Index/getTime'`
        （本轮 grep 实跑）；
      · 未定位请求类：findmethod RequestGetTime / RequestServerTime / GetTime
        均 0 命中；ProtoMsg.S_GetServerTime 是 socket 协议，不是本路由；
      · 同族热更闸门 Index/version 由网关内联实现并已回 now
        （server/gfserver.py:2624-2641，本轮读源码确认 `"now": str(now)`）。
    响应：结构合法的空对象 `{}`。**不编造时间键名**（now/server_time/timestamp
    都可能，无证据不猜）。实机验证点：若客户端取不到时间而卡加载，按
    crashlog 里的 get_Item 字面量再定形。
    """
    state.log_note("Index/getTime 请求（响应键名未取证，只回 {}）")
    return {}


@handler("Index/heartBeat")
def index_heart_beat(uid, req):
    """防沉迷心跳（游玩时长上报 + 剩余时间下发）。**信封 = 标准 JSON**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:410 `static+0xcd8
        'Index/heartBeat'`，紧邻 antiIndulgenceChange @0xcd0（本轮 grep 实跑）；
      · 响应键与**类型**：RequestHeartPackage.SuccessJsonHandleData
        （meta 95700 / VA 0x2e9b2e4，size 0x804），本轮 dis_one + keyscan
        实跑逐键读出：
          time              ← get_Int    （0x2e9b3e8，str w→[+0x34]）
          max_time          ← get_Int    （0x2e9b484，str w→[+0x38]）
          status            ← get_Bool   （0x2e9b520，strb→[+0x3c]）
          play_start        ← get_String （0x2e9b5c0，str x→[+0x48]）
          play_end          ← get_String （0x2e9b65c，str x→[+0x50]）
          is_legal_holidays ← get_Int    （0x2e9b6f8，str w→[+0x40]）
        六键都有 JsonData::Contains 守卫（缺键跳过），但契约列为 requiredKeys；
        客户端随后用 `[+0x34] < [+0x38]` 判「是否还有剩余时长」、用 status
        （[+0x3c]）判「是否被限制」，并把两个字符串交给
        SunBornUserCenter::SetUserCurrentPlayTime（0x2e9bad8）。
      · 请求体：RequestHeartPackage.Request（meta 95699 / VA 0x2e9b194）
        keyscan 无 JSON 键。
    响应（本地移植口径 = 不限制）：time=0 / max_time=0（`0 < 0` 不成立 → 不限时）、
    status=False（未受限）、play_start="" / play_end=""（无限制时段）、
    is_legal_holidays=0。
    **数值口径是推断**（本地移植不做防沉迷，取「零时长 + 未受限」这组自洽值），
    契约未实证，实机验证后再定形：若客户端把 max_time=0 当「已用完」而弹
    限制窗，改回 86400 量级再验。
    """
    return {"time": 0, "max_time": 0, "status": False,
            "play_start": "", "play_end": "", "is_legal_holidays": 0}


@handler("Index/ifNewMail")
def index_if_new_mail(uid, req):
    """新邮件红点查询。**信封 = 标准 JSON**（'#'+gzip）。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:142 `static+0x478
        'Index/ifNewMail'`（本轮 grep 实跑）；
      · 请求键 data_version/ab_version：RequestNewMail.Request（meta 94761 /
        VA 0x2ea3d70），本轮 keyscan 实跑打出 `KEY 'data_version'` ×3 与
        `KEY 'ab_version'` ×4；
      · 响应键 kick/if_new_mail：RequestNewMail.SuccessJsonHandleData
        （meta 94762 / VA 0x2ea4048），本轮 dis_one 实跑：kick 用 get_Bool
        （0x2ea4120，为 true 时弹 MessageBox 并把 [x19+0x20] 清零）、
        if_new_mail 用 get_Bool（0x2ea423c，写 [x19+0x38]）；两者之前都会
        Data::RemoveAllExpiredMails（0x2ea40e4）。keyscan 实跑同样只出这两键。
    响应：{"kick": False, "if_new_mail": <mail.json 里是否有未读>}。
    if_new_mail **取真实数据**（_index_has_unread_mail，口径见该函数），
    不写死 false —— 否则玩家永远看不到邮件红点。
    落账：无（纯查询）。注意本 handler 不触发 _settle_mail_path
    （handlers.py:2461 的 Index/getMailList 才做每日答谢邮件播种），所以
    「当天新发的答谢邮件」要等一次 getMailList/home 才会被红点看到。
    """
    return {"kick": False, "if_new_mail": _index_has_unread_mail()}


@handler("Index/japanGem")
def index_japan_gem(uid, req):
    """钻石余额查询（日服口径的 gem 面板）。**信封 = 标准 JSON**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:167 `static+0x540 'Index/japanGem'`
        （本轮 grep 实跑）；
      · 响应键 gem/gem_pay：RequestGemInfo.SuccessJsonHandleData（meta 94800 /
        VA 0x2e895b4），本轮 dis_one 实跑两键都是 get_Int
        （0x2e8965c `str w0,[x19,#0x3c]` / 0x2e8969c），keyscan 实跑同口径；
      · 请求体：RequestGemInfo.Request（meta 94799 / VA 0x2e8941c）keyscan
        无 JSON 键。
    响应：{"gem": <user_info.gem>, "gem_pay": <user_info.gem_pay>}（都转 int，
    客户端是 get_Int）。取真实 L1 值，不编造。
    写法参照 Index/recoverEnergy（handlers.py:3817）：读 L1 真实字段回客户端。
    """
    u = l1().get("user_info") or {}      # 只读，不用 state.ui（避免动缓存对象）
    return {"gem": int(u.get("gem") or 0),
            "gem_pay": int(u.get("gem_pay") or 0)}


@handler("Index/logCheatContent")
def index_log_cheat_content(uid, req):
    """作弊内容上报（客户端把可疑内容原文传回）。**信封 = 明文 ack**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:264 `static+0x848
        'Index/logCheatContent'`，紧邻 crashLog 的 SendClientLog @0x850
        （本轮 grep 实跑，同族上报）；
      · 未定位请求类：findmethod UploadUserLog / RequestUpload 均 0 命中；
        DataReportUploadTool 是通用上报工具类，非本路由。
    **最小安全骨架 —— 契约未实证，实机验证后再定形**：同族 Index/crashLog
    （handlers.py:30177，实测回 {} 即可）与 Index/downloadSuccess
    （handlers.py:30187）都是「客户端不读响应」；本路由信封是明文，故回 `[]`
    并登记 PLAIN_ACK_ROUTES，**不改任何状态**，只记日志留档。
    接线：需由接线脚本把 'Index/logCheatContent' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    state.log_note("Index/logCheatContent req=%r" % (str(req)[:300],))
    return []


@handler("Index/login")
def index_login(uid, req):
    """登录握手（客户端在网关 Index/index 之后补发）。**最小安全骨架**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:172 `static+0x568 'Index/login'`
        （本轮 grep 实跑）；
      · 未定位请求类：findmethod RequestLogin 0 命中；SunBornUserCenter /
        TxwyAndroidUserCenter 的 Login 是 SDK 层登录，不是网关路由；
      · 主数据由网关 Index/index 内联实现（server/gfserver.py:2657，本轮读
        源码确认：outdatacode → L1 原文，含登录结算）。
    **契约未实证，实机验证后再定形**：回结构合法的空对象 `{}`。
    不返回 L1 快照 —— 那是 Index/index 的职责，重复下发会与网关那份口径
    漂移（且 2.2MB 载荷会让本请求超时）。
    """
    state.log_note("Index/login 请求（契约未取证，只回 {}）")
    return {}


@handler("Index/modName")
def index_mod_name(uid, req):
    """改名。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:35 `static+0x120 'Index/modName'`
        （本轮 grep 实跑）；
      · 请求键 `new_name`：RequestChangeName.Request（meta 95284 /
        VA 0x27e7cdc），本轮 keyscan 实跑打出 2 次
        `JsonData/get_Item KEY 'new_name'`；
      · 信封：SuccessHandleData（meta 95285 / VA 0x27e7e78），keyscan 全空
        → 明文 ack。
    响应键：无。
    落账：user_info.name 与 user_friend_info.name 同步写（本档实测两处同名
    '水木艚泥'；自己的名片读 user_friend_info，同 Friend/set* 族
    handlers.py:28811 起口径）。空串/非字符串不落库（不拿坏值覆盖名字）。
    506 的 renameCard 枚举值为 13，成功回调扣一张。拒单不进成功回调。
    """
    def apply(d, fi):
        name = req.get("new_name")
        if not isinstance(name, str) or not name.strip():
            return "请输入有效的名称。"
        name = name.strip()
        if name == state.ui(d).get("name"):
            return "名称未变化。"
        if _item_num(d, 13) < 1:
            return "改名卡不足。"
        state.add_item(d, 13, -1)
        state.ui(d)["name"] = fi["name"] = name
    return _save_profile("Index/modName", apply)


@handler("Index/noticeRead")
def index_notice_read(uid, req):
    """公告已读回执（重登公告窗关闭时发）。**信封 = 明文 ack（必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:454 `static+0xe38
        'Index/noticeRead'`（本轮 grep 实跑）；
      · 请求键 `notice_id`：RequestReloginNoticeCallback.Request（meta 95859 /
        VA 0x281eb60），本轮 keyscan 实跑打出 4 次
        `JsonData/get_Item KEY 'notice_id'`；
      · 信封：SuccessHandleData（meta 95860 / VA 0x281ecfc，size 0x80），
        keyscan 全空 → 明文 ack。
    响应键：无。
    落账：**不落库**。L1 没有「公告已读集合」容器（本轮实跑 l1.json 顶层
    115 键中无 notice*），请求值无处安放；只记日志。本地移植公告由静态表驱动，
    重登再弹一次不影响功能。
    接线：需由接线脚本把 'Index/noticeRead' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    state.log_note("Index/noticeRead notice_id=%r（无落账点，只回 ack）"
                   % (req.get("notice_id"),))
    return []


@handler("Index/questionnaire")
def index_questionnaire(uid, req):
    """问卷 token 下发。**信封 = 标准 JSON**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:487 `static+0xf40
        'Index/questionnaire'`（本轮 grep 实跑）；
      · 请求键 questionnaire_id：RequestBannerToken.Request（meta 95964 /
        VA 0x27db6d8），本轮 keyscan 实跑打出
        `JsonData/get_Item KEY 'questionnaire_id'`；
      · 响应键 `token`：RequestBannerToken.SuccessJsonHandleData（meta 95965 /
        VA 0x27db8a4），本轮 keyscan 实跑打出 `KEY 'token'`（另有 '<token>'
        的 UI 占位字面量，非 JSON 键）。
    响应：{"token": <确定性派生串>}，派生口径见 _index_questionnaire_token。
    **token 的语义/格式未实证**（是否要能过问卷站校验不知道，本地移植也没有问卷
    站），故只保证「稳定的不透明字符串、同 uid + 同问卷每次一致」，不编造
    JWT/签名格式。实机验证点：若客户端把 token 拼进外部 URL，按实际报错定形。
    """
    qid = req.get("questionnaire_id")
    return {"token": _index_questionnaire_token(uid, qid)}


@handler("Index/quickFix")
def index_quick_fix(uid, req):
    """一键修复全部受损目标。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:400 `static+0xc88
        'Index/quickFix'`（本轮 grep 实跑）；
      · 请求键 gun_with_user_ids / sangvis_with_user_ids / squad_with_user_ids /
        vehicle_ids：RequestQuickFixAll.Request（meta 95635 / VA 0x2817764），
        本轮 keyscan 实跑按此顺序逐键打出（见 _index_quick_fix_all）；
      · 信封：SuccessHandleData（meta 95636 / VA 0x2817cd4，size 0xe90），
        keyscan 全空 → 明文 ack（不是 SuccessJsonHandleData）。
    响应键：无。
    落账：四类目标全部立刻修完（life 写满 + 摘 act 行），实现见
    _index_quick_fix_all；**不扣券**（计费口径未实证，见该函数注释）。
    参照 Gun/quickFix（handlers.py:16691）+ Index/fixUnbrokenTargets
    （handlers.py:16717）：前者证「修复完成必须写 life，只写 end_time 修不好」，
    后者证「同族盘点请求回明文 []」。
    接线：需由接线脚本把 'Index/quickFix' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    counts = (len(_gun_id_list(req.get("gun_with_user_ids"))),
              len(_gun_id_list(req.get("sangvis_with_user_ids"))),
              len(_gun_id_list(req.get("squad_with_user_ids"))),
              len(_gun_id_list(req.get("vehicle_ids"))))
    if any(counts):
        # 有目标才 mutate：state.mutate 无条件落盘 2.2MB L1，空请求不该写盘。
        n = state.mutate(lambda d: _index_quick_fix_all(d, req),
                         "Index/quickFix gun=%d sangvis=%d squad=%d vehicle=%d"
                         % counts)
        state.log_note("Index/quickFix 修完 %s 个目标（未扣券，计费口径未实证）"
                       % n)
    else:
        state.log_note("Index/quickFix 四个 id 列表皆空，不落盘（只回 ack）")
    return []


@handler("Index/rankGuns")
def index_rank_guns(uid, req):
    """梯队（人形）排行榜。**最小安全骨架 —— 契约未实证，实机验证后再定形**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:285 `static+0x8f0
        'Index/rankGuns'`，紧邻 rank 的 CheckRankingList @0x8e8
        （本轮 grep 实跑）；
      · 未定位请求类：findmethod InquireTeamData 0 命中；最接近的是
        RankingListUIController::RequestGetTeamData（meta 108648 /
        VA 0x3abd0f4），其 keyscan 只出 'Bg'（UI 字面量，非 JSON 键）；
      · 同族 Index/rank 已按空榜实现（handlers.py:30197），键集
        rank_list/count/rank_count/ranking_onlist_number/refresh_time/user_info
        来自 RankingListUIController::AnalysisRankData 反汇编字面量。
    响应：**直接复用 index_rank(uid, req)** 的空榜结构（空 rank_list + 自己的
    零成绩行）—— 本地移植没有别人的成绩，空榜合法，且与 Index/rank 完全同形，
    客户端用同一套解析器时不会踩键。
    ⚠ 本路由的响应键集**未单独取证**（契约 confidence=low），若实机发现
    rankGuns 读的是别的容器名，按 crashlog 定形。
    """
    return index_rank(uid, req)


@handler("Index/recoverBp")
def index_recover_bp(uid, req):
    """融合势能（BP/道具 603）恢复。**最小安全骨架 —— 契约未实证**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:136 `static+0x448
        'Index/recoverBp'`（本轮 grep 实跑）；
      · GameData::RecoverBPFromRequestJson（meta 88317 / VA 0x2fc2eac）存在，
        但 keyscan 无键；字面量 recover_bp_and_item603（litgrep idx 18383）
        暗示响应含 bp 与道具 603 的恢复量，但**无类可证键名**；
      · 同族 Battlepass/index 已有实现（handlers.py:9876），道具 603 的周期
        恢复也已在服务端落地（_settle_sangvis_bp 一族，handlers.py:10436 起，
        登录链 settle_sangvis_bp_now 调用）。
    响应：结构合法的空对象 `{}`。**不编造 recover_bp / item603 之类键名**。
    落账：不做 —— 603 的恢复由登录链与 Index/home 的 settle 完成，本路由再
    结算一次会造成双重入账。
    """
    state.log_note("Index/recoverBp 请求（响应键名未取证，只回 {}）")
    return {}


BASE_RESOURCE_PERIOD = 180  # 四基础资源自然恢复周期：每 3 分钟 +3/+3/+3/+1


def _base_resource_caps(u):
    """四基础资源自然恢复软上限：(等级 + 10) × 600。

    2026-12-19 实机校准：154 级人力 51776 时顶栏进度条约 172/328 格，
    对应上限 98400 = (154+10)*600；此前按 1500+lv*300 估算成 47700，
    误把尚未满的人力当成已超软上限。四项共用同一软上限；已在软上限之上
    的存货（如本档的弹药/口粮/零件）仍不自然增长，也不会被倒扣。
    """
    try:
        lv = max(1, int(u.get("lv") or 1))
    except (TypeError, ValueError):
        lv = 1
    cap = (lv + 10) * 600
    return cap, cap, cap, cap


def _base_resource_due(d, now=None):
    u = d.get("user_info") or {}
    ts = state.now() if now is None else int(now)
    try:
        base = int(u.get("last_recover_time") or 0)
    except (TypeError, ValueError):
        base = 0
    if base <= 0 or base > ts:
        return True
    return (ts - base) >= BASE_RESOURCE_PERIOD


def _settle_base_resources(d, now=None):
    """按 last_recover_time 每 180 秒自然恢复四基础资源（不超过软上限，不扣减已超上限资源）。"""
    u = state.ui(d)
    ts = state.now() if now is None else int(now)
    try:
        base = int(u.get("last_recover_time") or 0)
    except (TypeError, ValueError):
        base = 0
    if base <= 0 or base > ts:
        u["last_recover_time"] = str(ts)
        return 0, 0, 0, 0
    ticks = (ts - base) // BASE_RESOURCE_PERIOD
    if ticks <= 0:
        return 0, 0, 0, 0
    caps = _base_resource_caps(u)
    rates = (3, 3, 3, 1)
    keys = ("mp", "ammo", "mre", "part")
    deltas = []
    wallet = {}
    for k, rate, cap in zip(keys, rates, caps):
        try:
            cur = int(u.get(k) or 0)
        except (TypeError, ValueError):
            cur = 0
        if cur < cap:
            add = min(cap - cur, ticks * rate)
        else:
            add = 0
        deltas.append(add)
        if add > 0:
            wallet[k] = add
    if wallet:
        state.add_wallet(d, **wallet)
    u["last_recover_time"] = str(base + ticks * BASE_RESOURCE_PERIOD)
    return tuple(deltas)


def settle_base_resources_now():
    """登录结算入口：到期时补算四基础资源，未到期不写盘。"""
    if not _base_resource_due(l1()):
        return (0, 0, 0, 0)
    return state.mutate(_settle_base_resources, "四基础资源自然恢复")


@handler("Index/recoverResource")
def index_recover_resource(uid, req):
    """四基础资源 + 钻石的恢复查询（客户端每 3 分钟倒计时归零自动请求）。"""
    if _base_resource_due(l1()):
        rmp, rammo, rmre, rpart = state.mutate(
            _settle_base_resources, "Index/recoverResource 自然恢复")
    else:
        rmp = rammo = rmre = rpart = 0
    u = l1().get("user_info") or {}
    return {"recover_mp": rmp, "recover_ammo": rammo, "recover_mre": rmre,
            "recover_part": rpart, "gem": int(u.get("gem") or 0)}


@handler("Index/sendGift")
def index_send_gift(uid, req):
    """⚠ 路由名与语义不符：**Index/sendGift 实际是 CDKey（兑换码）入口**。

    **最小安全骨架 —— 契约未实证，实机验证后再定形**。

    证据来源：
      · 路由字段是 CDKey：tools/_simrecon_requrls_map.out:128
        `static+0x408 'Index/sendGift'`（本轮 grep 实跑）；
      · 反证「不是送礼」：RequestSendGift 已被 Dorm/skinToGun 占用 ——
        handlers.py:33146 注释实证 RequestSendGift.Request VA 0x2629224 的端点
        字面量是 'Dorm/skinToGun'，请求键 item_id/gun_with_user_id/num；普通
        送礼走 Dorm/giftToGun（handlers.py:33082）。
      · 字面量 show_cdkey 存在（litgrep idx 18241；L1 也有 show_cdkey=1），
        但 findmethod CDKey / RequestCDKey 0 命中 → **无法确定请求键名**。
    响应：结构合法的空对象 `{}`。不实现兑换逻辑（没有兑换码库，也不知道请求
    键是 code/cdkey/cd_key 中的哪个，更不知道响应键是 package 还是 item 列表）
    —— 实机抓包定键名后再补。
    """
    state.log_note("Index/sendGift(=CDKey 入口) 收到请求（键名未取证，只回 {}）"
                   " req=%r" % (str(req)[:200],))
    return {}


@handler("Index/setMailLock")
def index_set_mail_lock(uid, req):
    """锁定/解锁单封邮件。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:144 `static+0x488
        'Index/setMailLock'`（本轮 grep 实跑）；
      · 请求键 `mail_id`：RequestLockMails.Request（meta 94865 / VA 0x2e9ef18），
        本轮 keyscan 实跑打出 2 次 `JsonData/get_Item KEY 'mail_id'`；
      · 信封：SuccessHandleData（meta 94866 / VA 0x2e9f134，本轮 dis_one 实跑
        确认方法名），keyscan 全空 → 明文 ack。
    响应键：无。**与已实现的 Index/lockMail（handlers.py:2602）不同**：那条回
    整包邮件（_mail_result），本路由客户端只 CheckONE、不读邮件包。
    落账：语义照 Index/lockMail —— 命中行 if_locked 在 0/1 之间翻转，并写回
    mail.json（_save_mails handlers.py:342，行 schema 见 mails_content
    handlers.py:322）。
    接线：需由接线脚本把 'Index/setMailLock' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    mid = str(req.get("mail_id") or "")

    def apply(_d):
        for m in mails_content():
            if str(m.get("id")) == mid:
                m["if_locked"] = 0 if str(m.get("if_locked")) == "1" else 1
        return True

    state.mutate(apply, "Index/setMailLock id=%s" % mid)
    _save_mails()
    return []


@handler("Index/setUserName")
def index_set_user_name(uid, req):
    """设置用户名（登录流程内的改名入口）。**最小安全骨架 —— 契约未实证**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:171 `static+0x560
        'Index/setUserName'`，紧邻 login @0x568 / getTime @0x578
        （本轮 grep 实跑）；
      · 未定位请求类：findmethod RequestSetUserName 0 命中；
        LoginController::RequestSetUserName（meta 95082 / VA 0x23781c8，
        size 0x84）过小且 keyscan 无键，疑为转发壳；
      · 字面量 user_name 存在（litgrep idx 4560），但无类可证它是本路由的
        请求键。
    响应：结构合法的空对象 `{}`。**不落库**：真正的改名落账点已在本段的
    Index/modName（请求键 new_name 有 keyscan 实证），本路由请求键未取证，
    凭空按 user_name 解析可能把脏值写进名字。实机抓包定键名后再合并到
    modName 的落账逻辑。
    """
    state.log_note("Index/setUserName 收到请求（键名未取证，只回 {}）"
                   " req=%r" % (str(req)[:200],))
    return {}


@handler("Index/sevenAttendance")
def index_seven_attendance(uid, req):
    """七日补给进度。客户端按登录日数量解锁，按 type=14 邮件存在性显示可领。"""
    from .battle_settle import _settle_seven_login_now
    _settle_seven_login_now()
    rec = l1().get("user_record") or {}
    return {"seven_attendance_info": [],
            "seven_attendance_days": str(rec.get("seven_attendance_days") or "")}


@handler("Index/tips")
def index_tips(uid, req):
    """Tips（小贴士）已读列表同步。**信封 = 明文 ack（必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:300 `static+0x968 'Index/tips'`
        （本轮 grep 实跑）；
      · 请求键 `tips`：RequestSetTipsReadList.Request（meta 95250 /
        VA 0x262dc0c），本轮 keyscan 实跑打出 `JsonData/get_Item KEY 'tips'`；
        dis_one 实跑显示方法体先 WriteObjectStart 再逐键写（标准「请求体 =
        一个对象」写法）；
      · 信封：SuccessHandleData（meta 95251 / VA 0x262e0b4），本轮 keyscan
        实跑只打出 'RequestSetTipsReadList:' 日志字面量，**无 JSON 键**
        → 明文 ack。
    响应键：无。
    落账：把请求里的 tips 原样存进 L1 `tips_info`（本档实测该键存在且为
    null —— 空值说明客户端能容忍它缺失/为空）。只接受 list/tuple 或 str，
    其余类型不落库（不拿未知结构覆盖）。
    ⚠ 形状推断：`tips_info` 的官方 schema 未取证（可能是 id 数组、也可能是
    {type: [id…]}），这里只存「客户端自己发来的值」，不构造任何默认结构；
    实机验证后再定形。
    接线：需由接线脚本把 'Index/tips' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    raw = req.get("tips")
    if isinstance(raw, str) and "item_change:" in raw:
        # VA-11 限时咖啡厅允许回看剧情。每档每位客人只奖励一次，重试仍回文本 1。
        import event_control
        match = re.fullmatch(r"item_change:([1-8])", raw.strip())
        if not match or event_control.load_state()["campaigns"].get("c_-32") != "limited":
            return []
        step = int(match.group(1))

        def apply_va11(d):
            claimed = d.setdefault("va11_reward_steps", [])
            if step in claimed:
                return
            state.add_item(d, 8002, 100)
            claimed.append(step)

        state.mutate(apply_va11, "Index/tips VA-11 调酒 step=%d" % step)
        return {"__raw_text__": "1"}
    if isinstance(raw, (list, tuple)):
        value = list(raw)
    elif isinstance(raw, str) and raw:
        value = raw
    else:
        state.log_note("Index/tips tips=%r 类型不支持，不落库" % (raw,))
        return []

    def apply(d):
        d["tips_info"] = value
        return len(value)

    n = state.mutate(apply, "Index/tips 写 tips_info")
    state.log_note("Index/tips 落账 %s 项（tips_info schema 未取证）" % n)
    return []


@handler("Index/transferZone")
def index_transfer_zone(uid, req):
    """跨服/换区（服务器迁移）。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:36 `static+0x128
        'Index/transferZone'`（本轮 grep 实跑）；
      · 请求体：RequestChangeServer.Request（meta 95277 / VA 0x27e7fdc），
        本轮 keyscan 实跑无 JSON 键（空对象）；
      · 信封：SuccessHandleData（meta 95278 / VA 0x27e8120），本轮 keyscan
        实跑只打出 'MessageBox'（UI 字面量，非 JSON 键）→ 明文 ack。
    响应键：无。
    落账：**不改状态**。本地移植只有单区（user_info.transit_zone_status 存在但
    语义未取证），换区无处可去；只记日志，客户端拿到 ack 后自行弹提示。
    接线：需由接线脚本把 'Index/transferZone' 加进 gfserver.PLAIN_ACK_ROUTES。
    """
    state.log_note("Index/transferZone 请求（单区本地移植，无迁移目标，只回 ack）"
                   " req=%r" % (str(req)[:200],))
    return []


@handler("Index/update")
def index_update(uid, req):
    """客户端热更检查（补发）。**最小安全骨架 —— 契约未实证**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:175 `static+0x580 'Index/update'`，
        紧邻 login @0x568 / getTime @0x578（本轮 grep 实跑）；
      · 未定位请求类：findmethod RequestUpdate 只命中 RequestUpdateAchievement /
        RequestUpdateMedal（都不是本路由）；
      · 同族热更闸门 Index/version 由网关内联实现（server/gfserver.py:2624-2641，
        回 now/tomorrow_zero/month_zero/data_version/client_version/ab_version/
        is_kick/weekday/authentication_url —— 本轮读源码确认）。
    响应：结构合法的空对象 `{}`。**不重复下发版本键**：版本闸门在 Index/version
    与 Index/index 两处已闭环，本路由键名未取证，猜键名反而可能与网关那份
    打架。实机验证点：若客户端在本路由判「是否需要下载热更包」，按 crashlog
    再定形。
    """
    state.log_note("Index/update 请求（响应键名未取证，只回 {}）")
    return {}


def _first_squad_roster(d):
    """仅在普通 1-1 已胜、1-2 尚未胜的教学阶段同步编队所需的真实库存。"""
    wins = {str(r.get("mission_id")) for r in d.get("mission_with_user_info") or []
            if isinstance(r, dict) and str(r.get("mission_id")) in ("5", "6")
            and int(r.get("win_counter") or 0) > 0}
    if wins != {"5"}:
        return {}
    return {"gf_guide_roster": d.get("gun_with_user_info") or [],
            "gf_guide_contracts": _item_num(d, 1)}


@handler("Index/home")
def home(uid, req):
    """主界面数据（schema 取自 gfport 0137 样本，411KB）。

    手机端登录后必打；`{}` 会让 HomeController.RequestHomeDataHandler 在
    Badge.UpdateBadge 上空引用（crashlog 实证）。index_getmaillist 就是
    手机端的邮件列表数据源。
    """
    # 2026-12-20 成就回首页强制结算：先按官方阈值更新进度/完成ID，并把本次
    # 新完成成就奖励加入 mail.json；后面构造 index_getmaillist 时就会带上新信，
    # 客户端 RefreshRewardMail 才可在回主界面时立即弹出。
    try:
        import achievement_system as _ach
        _ach.on_home(uid)
    except Exception:
        # 成就算账失败不能把主界面打成 500；写日志便于真机诊断，保留既有 home。
        import traceback
        state.log_note("achievement home sync failed: " + traceback.format_exc()[-800:])
    _settle_mail_path()          # 卡琳娜每日复位 + 格琳娜每日答谢邮件
    settle_simulation_daily_now()  # 模拟作战票每日补到 12（_settle_mail_path 已含，留显式入口）
    settle_simulation_missions_now()  # 模拟作战 mission 行播种（缺 5235 行/trial uid 不写盘）
    settle_squad_skill_now()     # 到点的重装部队技能训练结算（F 组）
    settle_gun_upgrade_now()     # 到点的人形技能训练结算（批次1-4，upgrade_act_info）
    settle_datacell_now()        # 情报中心时钟对齐（G 组）
    settle_sangvis_bp_now()      # 融合势能 603 按 7200s 恢复到 6
    settle_gun_collect_now()     # 图鉴收集串迁移（持有但未收集）
    settle_blackcard_mirror_now()  # user_info.blackCardPieces/Exchange 镜像
    d = l1()
    # 妖精指令 / 机动装甲能源 / 四基础资源的时间恢复：有整周期到期才落盘，否则只读快照，
    # 避免 home 每次请求都写 2.2MB 的 L1（客户端 3 分钟一次心跳就会打 home）。
    if (_recovery_due(d, "user_info", "last_ssoc_change_time", _ssoc_interval())
            or _recovery_due(d, "user_record", "last_energy_recover_time", 3600)
            or _base_resource_due(d)):
        def _settle_all_res(x):
            return _settle_ssoc(x), _settle_energy(x), _settle_base_resources(x)

        ssoc, energy, base_res = state.mutate(_settle_all_res, "Index/home 资源自然恢复")
        d = l1()
    else:
        ssoc = (0, int((d.get("user_info") or {}).get("last_ssoc_change_time") or 0))
        energy = (0, int((d.get("user_record") or {}).get(
            "last_energy_recover_time") or 0))
        base_res = (0, 0, 0, 0)
    from .quest import _career_snapshot
    d, _, visible_mails = _career_snapshot()
    u = d["user_info"]
    return {
        "recover_mp": base_res[0], "recover_ammo": base_res[1],
        "recover_mre": base_res[2], "recover_part": base_res[3],
        "gem": int(u.get("gem", 0)),
        "all_favorup_gun": [],
        "all_favorup_sangvis": [],
        "last_favor_recover_time": int(u.get("last_favor_recover_time", 0)),
        "recover_ssoc": ssoc[0],
        "last_ssoc_change_time": ssoc[1],
        "recover_energy": energy[0],
        "last_energy_recover_time": energy[1],
        "kick": 0,
        "friend_messagelist": [],
        "friend_applylist": [],
        "squad_data_daily": d.get("squad_data_daily", []),
        # 电池红点只按**当前宿舍房间**判断（L1 记录最后访问的 dorm_id）；
        # 口径 = _bc_collectible，且必须是 int 本身（不是 1/0）：
        # RequestHomeData::SuccessJsonHandleData(0x2E9BDE8) 把 get_Int 写进
        # Data+0xB8，侧边栏显示该数值（FUSION_BATTERY_CONTRACT §5.1）。
        "build_coin_flag": _bc_collectible(d, _dorm_current_room(d)),
        "fetter_bounty_with_user": d.get("fetter_bounty_with_user", []),
        "is_bind": u.get("is_bind", "0"),
        # RequestHomeData::SuccessJsonHandleData(0x2E9BDE8)：
        #   career_quest_grade = {"<分组id>": "<当前档位id>"}（官方样本
        #   samples.json:248183；0x2e9d43c get_Keys + 0x2e9d554 Int32::Parse）。
        #   缺组会打 "CareerQuest list not exist id:0"（_log_full.txt:3890）。
        #   weekly 是 WeeklyQuestOverallInfo 行（不是 Index/Quest 的
        #   DailyQuestOverallInfo）；`{}` 会让 Badge.UpdateBadge →
        #   DailyQuestOverallInfo.get_DailyArr 对空串 Parse 抛 FormatException
        #   （crashlog 7342-7352）。
        "career_quest_grade": _career_grades(d),
        "weekly": _weekly_row(d, uid, _quest_period_ends(state.now())[1]),
        # 前线协议 pt：按当期口径下发（10606 = 当期 pt，见 _bp_pt_view），
        # 与 Battlepass/index、服务端 _bp_level 同口径，换期后等级从 0 起。
        "battlepass_pt_item": _bp_pt_view(d),
        "index_getmaillist": visible_mails,
        **_first_squad_roster(d),
        # 自律作战到期后，客户端的首页刷新要靠这份运行行判断“有到点任务”
        # 并发起 Automission/finishAutomission。此前只在 Index/index 和
        # Start/Finish 响应里带它，Index/home 不带：从战斗/其他页面回大厅
        # 时首页拿不到最新状态，直到进入作战列表才结算（2026-12-20 真机）。
        # 这里只回真实运行行，不提前删行/发奖；让客户端按正常协议结算，
        # 避免服务端私自清行后客户端无法展示结算面板。
        "auto_mission_act_info": d.get("auto_mission_act_info", []),
        "push_message_list": [],
    }


def _attendance_date(ts):
    import datetime
    return datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=8)))


def _attendance_month(ts):
    import calendar
    now = _attendance_date(ts)
    days = calendar.monthrange(now.year, now.month)[1]
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last = now.replace(day=days, hour=23, minute=59, second=59, microsecond=0)
    return first, last


def _attendance_period(first, last):
    """当月签到表（M17.2 用户口径：按一个月的日期排，不再用 STC 的 4×7 档期）。

    从当月 1 日起每 7 天一轮。STC attendance_info 只有 type2 活动档期，
    这里按现有 type1 月签规则生成当月全部日期，一行一天。"""
    start_time = first.strftime("%Y-%m-%d %H:%M:%S")
    end_time = last.strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for d in range(1, last.day + 1):
        row = {"day": str(d),
               "start_time": start_time,
               "end_time": end_time,
               "attendance_type": "1"}
        idx = ((d - 1) % 7) + 1          # 一周内的第几天（1..7）
        # 只放**非空**字段：客户端 AttendanceInfo..ctor 对 prize_id/gun_id 等
        # 走 Int64.Parse，给空串会抛 FormatException（M17 实证：整格空白）。
        if idx == 1:
            row["core"] = 100
        elif idx == 2:
            row["item_ids"] = "45-200"
        elif idx == 3:
            row["prize_id"] = 2702
        elif idx == 4:
            row["gem"] = 1000
        elif idx == 5:
            row["item_ids"] = "7-1"      # 戒指（5000 表 id=7 图标 Ring）
        elif idx == 6:
            row["item_ids"] = "41-30"
        elif idx == 7:
            row["item_ids"] = "43-3"     # 黑卡 ×3（5000 表 id=43 Skin_Exchange）
        rows.append(row)
    return rows


def _grant_attendance(d, row):
    """按 AttendanceInfo 构造器二选一，非零 prize_id 优先于行内奖励。"""
    from .common import _int_csv, _item_chunks, _prize_all_row

    pid = int(row.get("prize_id") or 0)
    if pid:
        # 5079 的七列投影缺 bp_pay，不能用它结清整格。
        row = _prize_all_row(pid)
        if not row or "bp_pay" not in row or "item_ids" not in row:
            raise ValueError("incomplete attendance prize %d" % pid)
    pkg = dict(row, gun_id=_int_csv(row.get("gun_id")))
    _grant_package(d, pkg)
    # 2702 同时给道具 10603 和演习体力。通用发包只处理前者。
    bp_pay = int(pkg.get("bp_pay") or 0)
    if bp_pay:
        state.add_res(d, bp_pay=bp_pay)
    if any(iid == 43 for iid, _ in _item_chunks(pkg.get("item_ids"))):
        from .social import _sync_blackcard_mirror
        _sync_blackcard_mirror(d)


def _attendance_all_rows():
    """STC attendance_info 全量行（4 档期 × 7 天 = 28，客户端签到窗是 4×7 网格）。"""
    import datetime
    rows = list(stc("attendance_info"))

    def key(r):
        try:
            s = int(datetime.datetime.strptime(
                str(r.get("start_time")), "%Y-%m-%d %H:%M:%S").timestamp())
        except Exception:
            s = 0
        return (s, int(r.get("day") or 0))

    rows.sort(key=key)
    return rows


def _attendance_progress(rec, day_start, ym):
    """返回本月已领数 N、下次可签时间 T 和今日是否可领。只读，异常时保留证据。"""
    def number(key):
        value = rec.get(key)
        if value is None or value == "":
            return 0
        # 不把坏值、浮点数或布尔值当作新档的零，时间须能由 506 的有符号整数表示。
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
            value = int(value)
        return value if type(value) is int and 0 <= value <= 2147483647 else -1

    count = number("attendance_type1_day")
    claimed = number("attendance_claim_day")
    next_time = number("attendance_type1_time")
    marker = rec.get("attendance_claim_ym")
    if count == claimed == next_time == 0 and marker in (None, ""):
        return 0, 0, True

    # 旧档 T 是次日零点。先减一天再判月份，否则上月最后一次领取会占用本月第一格。
    if claimed == 0 and next_time > 86400:
        claimed = next_time - 86400
    blocked = max(0, count), max(0, next_time), False
    if (count <= 0 or not 0 < claimed <= day_start or _bj_day_start(claimed) != claimed
            or next_time not in (0, claimed + 86400)):
        return blocked
    previous = _attendance_date(claimed)
    previous_ym = previous.strftime("%Y-%m")
    # 按领取月份验证 N，不能先按本月天数截断上月的 31，也不能清除不可信的旧月记录。
    if count > previous.day or marker not in (None, "", previous_ym):
        return blocked
    next_time = claimed + 86400
    if previous_ym != ym:
        return 0, next_time, True
    return count, next_time, claimed < day_start


def _attendance_display_day(count, days, next_time, end):
    """506 勾选 d < P 或 (T > E 且 P == 1)。P 仅用于响应，永不写进 L1。"""
    if count <= 0:
        return 0
    if count >= days and next_time > end:
        return 1
    # 仅异常满格且缺少跨月 T 时用 D+1，保留全勾而不伪造下次可签时间。
    return min(count, days) + 1


def prepare_attendance_login(text):
    """仅投影登录回包的 P/T，不改缓存原文或存档，不提前签入。"""
    data = json.loads(text)
    rec = data.get("user_record")
    if not isinstance(rec, dict):
        rec = data["user_record"] = {}
    day_start = _bj_day_start(state.now())
    first, last = _attendance_month(day_start)
    count, next_time, _ = _attendance_progress(rec, day_start, first.strftime("%Y-%m"))
    cursor = _attendance_display_day(count, last.day, next_time, int(last.timestamp()))
    for key, value in (("attendance_type1_day", cursor), ("attendance_type1_time", next_time)):
        rec[key] = value if type(rec.get(key)) is int else str(value)
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


@handler("Index/attendance")
def attendance(uid, req):
    """每日签到（M17 真数据版）。

    原生回调从顶层 attendance_typeN 数组逐行建格，进度另读顶层 attendantN 对象。

    领取语义：当日首次调用发放本月累计进度的下一格，断签不跳格，
    并把 user_record.attendance_type1_time 推到次日 00:00（北京）——客户端
    Data::NeedsAttendance 用它判"当天是否还需要弹签到窗"，所以当天只弹一次。
    活动签到（type2）按用户要求下线，回空列表。"""
    from .battle_settle import _settle_seven_login_now
    _settle_seven_login_now()

    def apply(d):
        # 进锁后只取一次时间，避免跨月时把上月表与本月领取日拼在一起。
        day_start = _bj_day_start(state.now())
        first, last = _attendance_month(day_start)
        ym = first.strftime("%Y-%m")
        rows = _attendance_period(first, last)
        rec = d.get("user_record")
        if rec is None:
            rec = d["user_record"] = {}
        if not isinstance(rec, dict):
            return 0, 0, 0, rows, {}
        count, next_time, eligible = _attendance_progress(rec, day_start, ym)
        signed = 0
        if eligible and count < len(rows):
            _grant_attendance(d, rows[count])
            count += 1
            signed = count
            next_time = day_start + 86400
            rec.update(attendance_type1_day=str(count), attendance_claim_day=str(day_start),
                       attendance_claim_ym=ym, attendance_type1_time=str(next_time),
                       attendance_type2_time=str(next_time))
        cursor = _attendance_display_day(count, len(rows), next_time, int(last.timestamp()))
        return signed, cursor, next_time, rows, rec

    # state.mutate 会无条件保存。同一把锁内仅在实际签入时提交月签与奖励。
    with state._lock:
        data = state.load()
        signed, cursor, next_time, all_rows, rec_now = apply(data)
        if signed:
            state.save(data, "Index/attendance")
    if signed:
        state.log_note("Index/attendance granted day=%d" % signed)
    # 形状（反汇编 RequestAttendanceInfoHandle 逐字节对照）：
    #   attendance_typeN  = LIST，逐项 → new AttendanceInfo(项)
    #   attendantN        = **DICT**（顶层，未加 Contains 保护被直接 get_Item
    #                       → 回数组会抛 "Instance of JsonData is not a dictionary"
    #                       把整个处理器打断 = 格子全空，M17 实证）
    #   项内键 = day/start_time/end_time/attendance_type/[prize_id]，与 STC 列同名。
    # seven_* 属于七日补给，不能用月签日期覆盖活动起点和登录天数。
    # 活动签到（期间限定，attendance_type2）按用户要求**下线**：回空列表，客户端
    #   的 type2 分支有 Count>=1 保护 → 不构造、左侧"活动签到"入口也随之消失。

    def _num(key, default=0):
        try:
            return int(float(rec_now.get(key) or default))
        except (TypeError, ValueError):
            return default

    return {"gf_signed_day": signed,
            "attendance_info": all_rows, "seven_attendance_info": [],
            "list": all_rows, "listAttendanceInfo": all_rows,
            "user_record_up": {},
            "seven_type": _num("seven_type", 3),
            "seven_start_time": _num("seven_start_time", 1641484800),
            "seven_spend_point": rec_now.get("seven_spend_point", "0"),
            "seven_attendance_days": str(rec_now.get("seven_attendance_days") or ""),
            "attendance_type1": all_rows,
            "attendant1": {"attendance_type1_day": cursor,
                           "attendance_type1_time": next_time},
            "attendance_type2": [],
            "attendant2": {}}


@handler("Fetter/orgInfo")
def fetter_org_info(uid, req):
    """羁绊/组织信息：L1 里同名块直出。"""
    d = l1()
    # 关于 org_info_with_user（据点总览 → 内部一览 的入口门槛）：
    # MotherBaseController::OnOrgMapClicked（VA 0x374ac08）先查
    # GameData.dicOrganizationStaffInfo（GameData+0x660），key 不存在就只发一次
    # RequestFetterGetOrgInfo 然后 return，**不加载界面**。
    # 2026-11-11 实测：服务端构造这个键（数组里放 {user_id,max_gun,max_fairy,
    # max_squad,max_sangvis,npc}）会被客户端 SuccessJsonHandleData 在
    # LitJson.JsonData.get_Item 抛
    #   InvalidOperationException: Instance of JsonData is not a dictionary
    # npc 放 [1] 和放 [] 都抛，说明它期望的形状与按字段名推测的不同（不是
    # 「npc 元素类型错」这种局部问题）。在反汇编出真实形状之前**不构造**，
    # 只透传 L1 里已有的值，避免每次 orgInfo 响应都污染客户端日志。
    # 图鉴入口（IllustratedBook/.../Btn_OrgMap → GotoScene(10101)）不查这个字典，
    # 是进入内部一览的可用路径。
    resp = {
        "fetter_with_user": d.get("fetter_with_user", []),
        "fetter_story_with_user": d.get("fetter_story_with_user", []),
        "fetter_bounty_with_user": d.get("fetter_bounty_with_user", []),
        "org_bounty_with_user": _org_bounty_claimed(d),
        "org_department_info": d.get("org_department_info", []),
    }
    if d.get("org_info_with_user"):
        resp["org_info_with_user"] = d["org_info_with_user"]
    return resp

def prepare_battlepass_login(text):
    """只改登录副本。506 先后从背包和协议读同一物品，均需当期总值。"""
    d = json.loads(text)
    # Index/index 最后一个登录响应钩子。仅移除 L1 副本中的服务端生涯账。
    d.pop("_career_quests", None)
    view = d["battlepass_pt_item"] = _bp_pt_view(d)
    amount = view["10606"]
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == "10606":
            it["number"] = amount
            break
    else:
        # 旧档有积分却缺物品行时，给客户端已有键覆盖逻辑补一行。
        if int(amount) > 0:
            d.setdefault("item_with_user_info", []).append({
                "id": state.next_id(d, "item_with_user_info"), "item_id": "10606",
                "number": amount, "last_recover_time": "0"})
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def prepare_adjutant_login(text):
    """Supply a roster-based default only when the user has no saved selection."""
    import json
    d = json.loads(text)
    multi = d.get("user_adjutant_multi") or {}
    rec = d.get("user_record") or {}
    if multi.get("single") or multi.get("combined") or rec.get("adjutant_multi") or rec.get("adjutant"):
        return text
    guns = [g for g in d.get("gun_with_user_info") or [] if isinstance(g, dict)
            and str(g.get("gun_id")).isascii() and str(g.get("gun_id")).isdigit() and int(g["gun_id"]) > 0]
    if not guns:
        return text
    gun = min(guns, key=lambda g:(str(g.get("team_id"))!="1",str(g.get("location"))!="1"))
    row = dict(index="0",target_type="1",target_id=str(gun["gun_id"]),skin_id=str(gun.get("skin") or 0),
               is_sexy="0",mod=str(gun.get("if_modification") or 0),background="0",adjutant_skin="0")
    d["user_adjutant_multi"] = {"single":[row],"combined":[]}
    return json.dumps(d,ensure_ascii=False,separators=(",",":"))
