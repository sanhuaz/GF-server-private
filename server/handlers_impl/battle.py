"""handlers.py 战场基础域原文搬运（源：server/handlers.py「战斗（M5.5g）」19383-19621、「随机地格」19622-20617、「友军（mission_ally_spots）」20618-20974、「机场刷敌（summon_enemy1）」20975-21330、「妖精/其它战场技能」26094-26498；段内混入的生涯任务进度域代码 26501-26975 未搬，留在原处）。"""
import hashlib
import json
import os
import time
from pathlib import Path

import state

from .common import l1, stc, handler, _cache, _lock, _stc_objs, _fi_int, _mi_int, _game_config_int, _item_chunks, _prize_package, _quest_tick, BASE


# ---------------------------------------------------------------- 战斗（M5.5g）

# 当前战斗态（内存）。**故意不写 L1**：客户端的 GameData 解析器要求
# `mission_act_info` 是字典，写 list 会抛 "Instance of JsonData is not a
# dictionary" → 登录弹"账号数据异常,解析失败"（2026-10-03 实证）。
# 真正的 L1 形态待解；重启服务端会丢战斗态（本阶段可接受）。
#
# 行动点数（AP）账本口径（2026-10-03 逆向 + 实机；2026-10-04 上限口径修正）：
# - AP 存在 `MissionAction+0x3c`，对象 = `[[GameData]]+0xb8+0x3a8`；
# - **客户端不自己扣**：`DeploymentController::RequestMoveTeamHandle`(0x20bb104)
#   在 0x20bc394 处 `MissionAction.ap = json['ap'].ToInt()` —— 即**移动的响应里
#   必须带 `ap`**，否则 LitJson 取缺键 → 0，屏幕立刻变「行动点数 00」（实测踩过）。
# - 每步成本 = `DeploymentTeamController::BaseMoveNeedCostAp`(0x2300ed8) = 1
#   （`CurrentNeedCostApAll` 再叠加 buff 成本，普通梯队就是 1）。
# - **每回合上限 = 己方机场数 + 己方指挥部数 + 己方梯队数**（用户口径，2026-10-04）：
#   机场/指挥部 = 归属为我方(belong=1) 且 type∈{1,3,7} 的点位（STC 5002 的 type：
#   1=指挥部、3=机场、7=重型机场；`DeploymentController::CanDeploy`(0x20dc258)
#   实测这三类都是可部署点，各 +1）；梯队数 = 图上我方梯队条数（spot_act_info）。
#   归属初值取 STC belong 列（_battle_belong），队伍走上敌方/中立机场/指挥部
#   即改写（占领），下回合起算进上限——GFL 口径：AP 每回合**重置**为该上限，
#   不跨回合累积。
# - 旧的「恒定 2」只在拿不到地图点位表时兜底（BATTLE_AP_PER_TURN）。
BATTLE_AP_PER_TURN = 2
BATTLE_MOVE_COST = 1
# 计入 AP 上限的点位类型：1=指挥部 / 3=机场 / 7=重型机场（CanDeploy 0x20dc258 实证）
BATTLE_AP_SPOT_TYPES = (1, 3, 7)
_BATTLE = {"mission_id": 0, "spot_id": 0, "spot_act_info": [], "belong": None,
           "turn": 1, "ap": BATTLE_AP_PER_TURN, "seed": 0,
           # 已结算但客户端还没收到的占领点位（见 _settle_spot_capture）
           "pending_spot_change": [],
           # 规格 C：endTurn 已结算的回合号（迟到 teamMove 兜底判定）。
           "turn_ended": 0,
           # 支援限流账本：-1 = 本局还没算过（_apply_ally_set 会按 5016
           # 重新查）；mission_start 会写成本局的 support_available。
           "support_limit": -1, "support_team_ids": [], "support_result": {}}
# 战斗态落盘：服务端重启（改代码/换清单）不该丢进行中的战斗——重启后按
# 同一份账本接着算 AP/回合。文件在 server/data/，纯运行时状态，可随时删。
_BATTLE_STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "battle_state.json"

# 夜战「视野」闸门（2026-10-03 逆向结论，见 docs/M5.5_spotaction_breakthrough.md 续三）：
# 夜战图（specialType==Night）里 DeploymentSpotController::get_Show()(0x2859d04) 在战斗阶段
# 返回的就是 self.show(+0x171)，而 show 全二进制只有 set_Show(0x285d7a4) 一个写入点，
# 其唯一调用者是 DeploymentController::CheckSpotsShow(0x20dba70)，而后者只在
# DeploymentBackgroundController::RequestMissionCombinationHandle(0x2f8c440) 里被调用 ——
# 也就是「作战准备面板打开时」算一次。那一刻队伍还没落位（落位在部署阶段、startMission 之前），
# 可见集合为空 ⇒ 所有点位 show=false（运行时实测：24 个点位只有队伍所在机场 show=1）。
# 之后客户端不再重算，于是点相邻点位命中 `!get_Show()` 分支 → 提示
# 「夜战中非视野单位不可部署！」并把选中取消，队伍永远动不了。
# 绕过办法：把地图模式报成 Normal —— get_Show() 对 specialType != 1 恒返回 true。
# 代价：夜战专属逻辑（AnalysisNightEnemy 的夜战敌队创建、夜战材质/夜视渲染）随之关闭。
# 要恢复夜战：先找到「队伍落位后重算 CheckSpotsShow」的触发点（本 build 里没找到调用者）。
#
# 2026-10-04 定案：**默认按任务真实 special_type 下发**（STC 5016），夜战图走
# night_spots + night_enemy 分支——这是客户端建夜战敌队的唯一路径
# （敌队在 `Mission/startEnemyTurn` 里由 AnalysisNightEnemy(json,true) 创建，
# 实机验证 20/20 建出并显示；白天路径 CheckStartMissionEnemyData 要的
# GameData 点位字典实测为空，建不出敌队）。
# 旧绕过（恒定报 Normal）保留为 GF_DAY=1 排查开关。
NIGHT_VISION_BYPASS = os.environ.get("GF_DAY", "0") == "1"

# 地图点位表：mission_id -> [[spot_id, belong, type, route, enemy_team_id, package], ...]
# 来源 = 客户端 STC 表 5002（Cmd.StcSpot），由 tools/gen_map_spots.py 生成到
# server/data/map_spots.json（3,109 张图 / 61,294 个点位）。
# 表列口径（Cmd.StcSpot 字段序）：id / mission_id / type / special_eft / route /
# coordinator_x / coordinator_y / enemy_team_id / ally_team_id / belong /
# random_get / map_type / curve_control / active_cycle / durability / map_route /
# map_code / hostage_info / building_id / forbid_specialspot / map_num / package /
# auto_teleport / spot_effect / access_type / code。
# route 是邻接点位（逗号分隔），后面做移动合法性校验/自动战斗 AI 要用；
# enemy_team_id 是敌队配置 id（接 enemy_instance_info 时要用）。
_MAP_SPOTS_CACHE = None


def _map_spots(mid):
    """取某任务的全图点位；缺表时退回空（调用方兜底成「只给已知那一个点位」）。"""
    global _MAP_SPOTS_CACHE
    if _MAP_SPOTS_CACHE is None:
        try:
            with open(os.path.join(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "map_spots.json"), "r",
                    encoding="utf-8") as fh:
                _MAP_SPOTS_CACHE = json.load(fh)
        except Exception:  # noqa: BLE001 —— 缺文件/坏文件都不该让战斗挂掉
            _MAP_SPOTS_CACHE = {}
    return _MAP_SPOTS_CACHE.get(str(mid)) or []


# 建筑实例表：mission_id -> {spot_id: {building_id, spot, belong, defender}}。
# 由 tools/gen_mission_buildings.py 从官方 5002.building_id + 5015 生成到
# server/data/map_buildings.json（1,583 张图 / 7,790 个建筑实例）。
# 字段依据见该工具 docstring 与 ASSET_DIFF §3.3；运行时客户端
# MissionAction::ReadBuildingAction(0x2965DDC) + BuildingAction::SetData
# (0x2901F90) 只读 building_id/spot/belong/defender 四个 int。
# 开关（2026-10-28 起默认全开：数据全部来自官方 5002/5015，详见
# _building_info_enabled 的 docstring——旧的「只开 OPS20」默认会让 OPS62
# 等活动图 building_info 为空，CheckAnim NRE→部署黑屏）：
#   不设环境变量                        所有有 5002 建筑行的图都下发
#   GF_BUILDING_INFO=0                  全部关闭（回旧空对象）
#   GF_BUILDING_INFO_MISSIONS=11889,..  只对列出的 mission 生效（覆盖默认）
_MAP_BUILDINGS_CACHE = None
_MAP_BUILDINGS_MTIME = None
BUILDING_INFO_DEFAULT_MAPS = ("OPS20_Y",)


def _map_buildings_all():
    global _MAP_BUILDINGS_CACHE, _MAP_BUILDINGS_MTIME
    path = os.path.join(BASE, "data", "map_buildings.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _MAP_BUILDINGS_CACHE is None or _MAP_BUILDINGS_MTIME != mtime:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                _MAP_BUILDINGS_CACHE = json.load(fh)
            _MAP_BUILDINGS_MTIME = mtime
        except (OSError, ValueError):
            return {}
    return _MAP_BUILDINGS_CACHE or {}


def _building_info_enabled(mid):
    """建筑下发开关（每次读环境变量，方便不重启灰度）。

    默认**开启**：数据只来自官方 5002.building_id + 5015（全部能在 5015
    找到，见 tools/gen_mission_buildings.py），没有建筑行的图自然回 {}。
    2026-10-28 实机（round_i3_16/17）：OPS62 战斗点部署地图全黑 +
    `BuildingAction.get_buildingInfo ← DeploymentSpotController.CheckBuild ←
    DeploymentBackgroundController.CreateSpots` NRE，而该 mission 在
    map_buildings.json 里有 3-21 个建筑实例——旧的“只开 OPS20_Y”默认把
    其余活动图压成空 building_info，是黑屏链的上游。活动/普通图都按
    5002 真值下发；同批灰域 5xxxxx 没有 5002 建筑行，仍回 {}。
      GF_BUILDING_INFO=0/off/false        全部关闭（回旧空对象）
      GF_BUILDING_INFO_MISSIONS=11889,..  只对列出的 mission 生效（覆盖默认）
    """
    mode = (os.environ.get("GF_BUILDING_INFO") or "").strip().lower()
    if mode in ("0", "off", "false"):
        return False
    only = (os.environ.get("GF_BUILDING_INFO_MISSIONS") or "").strip()
    if only:
        return str(mid) in {x.strip() for x in only.split(",") if x.strip()}
    return True


def _mission_buildings(mid):
    """该任务的建筑实例映射；未开启/无数据回 {}（旧图不受影响）。"""
    if not _building_info_enabled(mid):
        return {}
    rows = _map_buildings_all().get(str(mid)) or {}
    return {str(sid): dict(v) for sid, v in rows.items()}


# 5002 的额外列（special_eft / ally_team_id / random_get / active_cycle /
# forbid_specialspot / map_code / spot_effect / code / hostage_info），由
# tools/gen_mission_battle_tables.py 生成到 server/data/map_spots_extra.json。
# map_spots.json 保持旧 6 列格式不变，这里按需附加；缺文件时全空
# （不影响移动/敌队）。hostage_info（'hostage_id,hostage_hp'）是 5073
# 1404 saveHostage 的静态人质来源，见 _spot_hostage_fields/_map_hostages。
_MAP_SPOTS_EXTRA_CACHE = None
_MAP_SPOTS_EXTRA_MTIME = None


def _map_spots_extra_all():
    global _MAP_SPOTS_EXTRA_CACHE, _MAP_SPOTS_EXTRA_MTIME
    path = os.path.join(BASE, "data", "map_spots_extra.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _MAP_SPOTS_EXTRA_CACHE is None or _MAP_SPOTS_EXTRA_MTIME != mtime:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                _MAP_SPOTS_EXTRA_CACHE = json.load(fh)
            _MAP_SPOTS_EXTRA_MTIME = mtime
        except (OSError, ValueError):
            return {}
    return _MAP_SPOTS_EXTRA_CACHE or {}


def _map_spot_extras(mid):
    """mission_id -> {spot_id(str): {special_eft, spot_effect, ...}}。"""
    return _map_spots_extra_all().get(str(mid)) or {}


def _map_spot_extra(mid, spot_id):
    return _map_spot_extras(mid).get(str(spot_id)) or {}


def _parse_hostage_info(raw):
    """5002.hostage_info（'hostage_id,hostage_hp'，如 '9111,1'/'5,1'）→
    (hostage_id, hostage_hp)。空值/坏值回 (0, 0)。

    依据：5002 列序（tools/gen_mission_battle_tables.py）第 17 列
    hostage_info；客户端 spot_act_info 行读 hostage_id/hostage_hp/
    hostage_max_hp（_enemy_spot_rows docstring 的 CheckStartMissionEnemyData
    读点）。旧实现 map_spots.json 只投影 6 列，hostage_info 全丢，
    导致 1404 saveHostage 条件在客户端/服务端都没有人质数据。
    """
    parts = [p.strip() for p in str(raw or "").replace("|", ",").split(",")]
    if not parts or not parts[0].isdigit() or int(parts[0]) <= 0:
        return 0, 0
    hid = int(parts[0])
    try:
        hp = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
    except (TypeError, ValueError):
        hp = 1
    return hid, max(1, hp)


def _spot_hostage_fields(mid, spot_id):
    """spot_act_info 行的人质三键（无 static hostage_info 时全 0）。"""
    hid, hp = _parse_hostage_info(
        _map_spot_extra(mid, spot_id).get("hostage_info"))
    return {"hostage_id": hid, "hostage_hp": hp if hid else 0,
            "hostage_max_hp": hp if hid else 0}


def _map_hostages(mid):
    """mission_id -> {spot_id: hostage_id}（来自 5002.hostage_info）。"""
    out = {}
    for sid, extra in _map_spot_extras(mid).items():
        hid, _hp = _parse_hostage_info((extra or {}).get("hostage_info"))
        if hid:
            try:
                out[int(sid)] = hid
            except (TypeError, ValueError):
                continue
    return out


def _spot_if_random(mid, spot_id):
    """5002.random_get（随机地格标志）：extra 里是 1 才回 1，否则 0。

    旧实现把 `if_random` 恒写 0，客户端因此从不触发随机地格事件。
    真源见 map_spots_extra.json（同 spot 也带 ally_team_id，供预设友军
    使用；但随机事件本身与友军无关，见下方「随机地格」注释）。
    """
    try:
        return 1 if int(_map_spot_extra(mid, spot_id).get("random_get") or 0) else 0
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------- 随机地格
# 客户端不掷骰（2026-10-23 运行时反汇编）：
#   `DeploymentController::RequestMoveTeamHandle`(0x20bb104) 把 teamMove 响应的
#   JsonData 原样交给 `DeploymentController::AddPlayRendomPerformance`
#   (0x20bd070；调用点 0x20bc7d8 mov x1,x20 / 0x20bc7dc bl)，后者按**根对象键**
#   建面板：mp/ammo/mre/part → type 0/1/2/3（值写 parameter），enemy_team_id →
#   type 11（值写 parameter）；面板 Play(0x26f03dc) 只做文字/图片展示，没有 RNG。
#   OnClick(0x26e8440) 对四项资源做 `current + parameter`，只改客户端本地
#   UserInfo（set_mp 0x37808cc / set_ammo 0x3780b7c / set_mre 0x3780a24 /
#   set_part 0x3780cd4，无任何 Request/HTTP），所以落账必须由服务端在同一个
#   teamMove 响应里完成，否则重登/换设备就丢。
#   战斗随机点（5002.enemy_team_id 非 0，如 mission 11 spot 153 = 29）由
#   OnClick case11 写 checkSpotAction+0x24 后调 CheckBattle；服务端只要保证
#   响应里的 enemy_team_id 与 startMission 的敌队行（_spot_act_rows）一致。
#
# 随机地格与友军无关：旧实现的 skip_random 是为了等客户端弹 Friend/teamGuns
# 面板，该耦合已证伪并移除（随机点照常占领、响应照常带 new_spot_change）。
RANDOM_EVENT_ENABLED = os.environ.get("GF_RANDOM_EVENT", "1") != "0"
RANDOM_EVENT_RES_KEYS = ("mp", "ammo", "mre", "part")
RANDOM_EVENT_RES_MIN = 5
RANDOM_EVENT_RES_MAX = 20
RANDOM_EVENT_SEED_FALLBACK = 20261003


def _battle_seed():
    """本场战斗种子（mission_start 每局新取）；无账本/坏值时回退常量。

    只读 _BATTLE：响应/点位行里的 seed 必须与随机地格派生的种子同源，
    不能在响应构造处各自写死。
    """
    try:
        return int(_BATTLE.get("seed") or RANDOM_EVENT_SEED_FALLBACK)
    except (TypeError, ValueError):
        return RANDOM_EVENT_SEED_FALLBACK


def _map_spot_enemy_team(mid, spot_id):
    """5002.enemy_team_id（静态列）；缺表/缺行回 0。"""
    try:
        sid = int(spot_id or 0)
    except (TypeError, ValueError):
        return 0
    for row in _map_spots(mid):
        try:
            if int(row[0]) == sid:
                return int(row[4] or 0)
        except (IndexError, TypeError, ValueError):
            continue
    return 0


def _random_event_for_spot(mid, spot_id, seed):
    """随机地格结果（纯函数，可测）：同 (mid, spot_id, seed) 恒返回同一 dict。

    返回 None = 该点不是随机地格；{"enemy_team_id": N} = 战斗随机点；
    否则 {四项资源之一: 正数 int}（5..20，客户端 OnClick 做 current+delta；
    随机地格只有正收益，旧的负值分支已移除）。
    用 sha256(seed:mission:spot) 派生，不依赖全局 random 状态，重放/重启后一致。
    """
    try:
        mid = int(mid or 0)
        spot_id = int(spot_id or 0)
        seed = int(seed or RANDOM_EVENT_SEED_FALLBACK)
    except (TypeError, ValueError):
        return None
    if not spot_id or not _spot_if_random(mid, spot_id):
        return None
    eteam = _map_spot_enemy_team(mid, spot_id)
    if eteam:
        return {"enemy_team_id": eteam}
    digest = hashlib.sha256(
        ("%d:%d:%d" % (seed, mid, spot_id)).encode("ascii")).digest()
    roll = int.from_bytes(digest[:8], "big")
    key = RANDOM_EVENT_RES_KEYS[roll % len(RANDOM_EVENT_RES_KEYS)]
    span = RANDOM_EVENT_RES_MAX - RANDOM_EVENT_RES_MIN + 1
    amount = RANDOM_EVENT_RES_MIN + (roll >> 8) % span
    return {key: amount}


def _spot_runtime_enemy_team(spot_id):
    """运行时 spot_act_info 里该点的 enemy_team_id；没有行回 None。

    战斗随机点打赢后 battleFinish 会把该行 enemy_team_id 清零；用它区分
    「还没打/打输了」与「已击破」，避免打完后重复弹战斗。
    """
    try:
        sid = int(spot_id or 0)
    except (TypeError, ValueError):
        return None
    for row in _BATTLE.get("spot_act_info") or []:
        if int(row.get("spot_id") or 0) == sid:
            try:
                return int(row.get("enemy_team_id") or 0)
            except (TypeError, ValueError):
                return 0
    return None


def _random_event_for_move(mid, frm, to, pid):
    """teamMove 落点随机事件：返回 (幂等键, 事件 dict) 或 (None, None)。

    幂等键 (mission:spot:team) 只对资源事件记账：客户端 OnClick 没有回执，
    teamMove 重试/断线重放若再次扣款就是凭空损失。战斗事件不记 done——
    打输后（敌方行还在）还要能再触发，打赢后运行时行已清零，自然不再触发。
    """
    if not RANDOM_EVENT_ENABLED:
        return None, None
    try:
        mid = int(mid or 0)
        frm = int(frm or 0)
        to = int(to or 0)
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return None, None
    if not to or frm == to:
        return None, None
    key = "%s:%s:%s" % (mid, to, pid)
    done = _BATTLE.setdefault("random_events_done", {})
    if key in done:
        return None, None
    ev = _random_event_for_spot(
        mid, to, int(_BATTLE.get("seed") or RANDOM_EVENT_SEED_FALLBACK))
    if not ev:
        return None, None
    if "enemy_team_id" in ev:
        runtime = _spot_runtime_enemy_team(to)
        if runtime is not None and not runtime:
            return None, None
        return key, ev
    done[key] = dict(ev)
    return key, ev


def _apply_random_event_wallet(mid, spot_id, pid, ev, d=None):
    """把资源事件写 L1（user_info + explore_info），返回实际增量 dict。

    落账口径 = state.add_wallet（state.py:89）：客户端顶栏/扣款钱包从
    explore_info 重建，只写 user_info 会在下次登录被覆盖。
    d=None 时自带 state.mutate（teamMove 路径原口径）；传入 d 时**就地**
    落账（调用方已在 state.mutate 闭包里——嵌套 mutate 会读盘上旧快照、
    外层保存时把内层改动覆盖掉，模拟作战扫荡必须走这个分支）。
    """
    kv = {}
    for key in RANDOM_EVENT_RES_KEYS:
        if key in (ev or {}):
            try:
                val = int(ev[key])
            except (TypeError, ValueError):
                continue
            # 正常路径 _random_event_for_spot 只产正数；旧账本/异常事件里
            # 的负值一律按 0 处理，避免随机地格再出现负收益。
            kv[key] = max(0, val)
    if not kv:
        return {}
    note = ("randomEvent mission=%s spot=%s team=%s %s"
            % (mid, spot_id, pid, json.dumps(kv, ensure_ascii=False,
                                             sort_keys=True)))
    if d is not None:
        state.add_wallet(d, **kv)
    else:
        state.mutate(lambda x: state.add_wallet(x, **kv), note)
    return kv


def _route_ids(text):
    out = []
    for part in str(text or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def _map_spot_routes(mid):
    """spot_id -> 邻接 spot_id 集合（STC 5002 route 列）。"""
    routes = {}
    for sid, _bel, _typ, route, _enemy, _pkg in _map_spots(mid):
        routes[int(sid)] = set(_route_ids(route))
    return routes


def _route_reachable(routes, start, target):
    """沿 5002 route 邻接做 BFS：start 能否到达 target（同点视为可达）。"""
    try:
        start = int(start)
        target = int(target)
    except (TypeError, ValueError):
        return False
    if start == target:
        return True
    if start not in routes:
        return False
    seen = {start}
    queue = [start]
    while queue:
        cur = queue.pop(0)
        for nxt in routes.get(cur) or []:
            if nxt in seen:
                continue
            if nxt == target:
                return True
            seen.add(nxt)
            queue.append(nxt)
    return False


def _route_next_hop(routes, start, targets, blocked=(), *, max_steps=None):
    """沿 route 邻接 BFS 到最近 target，返回从 start 出发的**第一跳**；无路回 0。

    blocked 里的点不作为中转/终点（例如当前敌占点）。targets 为空或
    start 不在图里返回 0。max_steps 限制到目标的总边数，默认不限。
    """
    try:
        start = int(start)
    except (TypeError, ValueError):
        return 0
    if start not in routes:
        return 0
    blocked = {int(x) for x in blocked or ()}
    goals = set()
    for t in targets or ():
        try:
            t = int(t)
        except (TypeError, ValueError):
            continue
        if t != start and t not in blocked:
            goals.add(t)
    if not goals:
        return 0
    parent = {start: 0}
    queue = [(start, 0)]
    while queue:
        cur, depth = queue.pop(0)
        if max_steps is not None and depth >= max_steps:
            break
        for nxt in sorted(routes.get(cur) or []):
            if nxt in parent or nxt in blocked:
                continue
            parent[nxt] = cur
            if nxt in goals:
                hop = nxt
                while parent[hop] not in (0, start):
                    hop = parent[hop]
                return hop if parent[hop] == start else 0
            queue.append((nxt, depth + 1))
    return 0


# 任务 special_type 表：mission_id -> special_type（1=夜战）。
# **真源 = STC 5016 的 special_type 列**（列名见 _table_meta.json，0-based 索引 8）。
# server/data/mission_special.json 是早期 tools/gen_mission_special.py 的派生物，
# 已过期（实测 125/131 误报为 1，全表 2 处不一致，夜战数 1142 vs 1140）。
# 现在优先读 5016；只有 5016 缺行/缺列时才退回旧 JSON。
_MISSION_SPECIAL_CACHE = None


def _mission_special_type(mid):
    """任务的 special_type（1=Night）。5016 真值优先，旧派生物仅兜底。"""
    row = _mission_index().get(str(mid))
    if row is not None:
        try:
            return int(row.get("special_type") or 0)
        except (TypeError, ValueError):
            pass
    global _MISSION_SPECIAL_CACHE
    if _MISSION_SPECIAL_CACHE is None:
        try:
            with open(os.path.join(BASE, "data", "mission_special.json"),
                      "r", encoding="utf-8") as fh:
                _MISSION_SPECIAL_CACHE = json.load(fh)
        except Exception:  # noqa: BLE001
            _MISSION_SPECIAL_CACHE = {}
    try:
        return int(_MISSION_SPECIAL_CACHE.get(str(mid)) or 0)
    except (TypeError, ValueError):
        return 0


def _battle_spot_act():
    return _BATTLE.get("spot_act_info") or []


def _battle_belong():
    """运行时点位归属 {spot_id: belong}（1=我方 / 2=敌方 / 3=中立）。

    初值 = STC 5002 的 belong 列，**再用本场 spot_act_info 里「有己方单位」
    的行覆盖为 1**（占领/合围之后由 `_settle_spot_capture` /
    `_settle_surround` 继续改写）。补这一步的原因：部署阶段
    `_BATTLE["belong"]` 被清成 None，首次取用时只读静态列；若部署点位在
    5002 里标的是中立(3)/敌方(2)，夜战图下发的 night_spots 会把**己方梯队
    站着的格子**画成白/红（`AnalysisNightSpots` 是夜战唯一重画通道，读的就是
    本表）。白天图的 spot_act_info 行自带 belong=1 能掩盖这个缺陷，夜战图不行。
    """
    bel = _BATTLE.get("belong")
    if not isinstance(bel, dict):
        bel = {}
        for sid, b, _typ, _route, _enemy, _pkg in _map_spots(_BATTLE.get("mission_id") or 0):
            bel[int(sid)] = int(b)
        # 部署/增援后 spot_act_info 里带己方单位（梯队/铁血/机甲）的点位
        # 归属必为我方；只覆盖这三个字段，友军(ally_instance_ids) 不算
        # 玩家占领（见 `_move_ally_spot_row` 的 ally_captured_spots 口径）。
        for row in _BATTLE.get("spot_act_info") or []:
            try:
                sid = int(row.get("spot_id") or 0)
            except (TypeError, ValueError):
                continue
            if not sid:
                continue
            if any(int(row.get(k) or 0) for k in _BATTLE_PERSON_FIELDS):
                bel[sid] = 1
        _BATTLE["belong"] = bel
    else:
        # 恢复态键类型归一（2026-11-24 第 8 轮）：服务端重启后
        # `_load_battle_state` 从 battle_state.json 恢复，
        # **JSON 对象的键必然是字符串**（"1348"），而本模块全部用 int 键
        # 读写（`bel.get(int(sid))` / `bel[int(sid)] = 1`）。不归一会出现：
        #   (a) `_night_spots` 的 `bel_runtime.get(int(sid), 静态列)` 全 miss
        #       → 已占领点位被按 5002 静态值重画（1-1 的 1348 静态 belong=3，
        #       占领后回退成中立白格）；
        #   (b) `_settle_surround` 的 norm 全取 0→3，合围条件永不成立
        #       （1-1 的 1351 应被我方 1348/1352 合围，回合 3 内无法实现）；
        #   (c) 重启后 settle 写 int 键、恢复值仍是字符串键，同一点两套归属。
        # 恢复后的内存态只能有**唯一形态**（int 键）。
        # 归一规则 = 按插入序覆盖：字符串键是恢复值、int 键是恢复后新写入的
        # 运行时变化，后者必须胜出（dict 保序，后写覆盖前写）。幂等。
        fixed = {}
        dirty = False
        for k, v in bel.items():
            try:
                norm_k = int(k)
                norm_v = int(v)
            except (TypeError, ValueError):
                dirty = True
                continue
            if not isinstance(k, int):
                dirty = True
            fixed[norm_k] = norm_v
        if dirty:
            _BATTLE["belong"] = fixed
            bel = fixed
            print("[battle] belong keys normalized to int (%d spots)"
                  % len(fixed), flush=True)
    return bel


def _battle_ap_max():
    """本回合 AP 上限 = 己方机场 + 己方指挥部 + 己方梯队（口径见上方注释）。

    拿不到地图点位表时退回 BATTLE_AP_PER_TURN（旧口径），保证战斗还能打。
    """
    mid = _BATTLE.get("mission_id")
    spots = _map_spots(mid) if mid else []
    if not spots:
        return BATTLE_AP_PER_TURN
    bel = _battle_belong()
    n = 0
    for sid, b, typ, _route, _enemy, _pkg in spots:
        if int(typ) in BATTLE_AP_SPOT_TYPES and int(bel.get(int(sid), int(b))) == 1:
            n += 1
    for row in _battle_spot_act():
        if int(row.get("team_id") or 0):
            n += 1
    return n if n > 0 else BATTLE_AP_PER_TURN


def _battle_capture(spot_id):
    """队伍走上敌方/中立机场或指挥部即占领（GFL 口径：走到即换归属）。

    只改运行时归属表；AP 上限在**下回合开始**时按新归属重算（不即时加）。

    目标点位上**还有守军**（任一行 enemy_team_id 非 0）时不占领：归属留原值、
    不写 captured_spots。走到敌方指挥部 ≠ 占领指挥部 —— 归属由清敌后的
    battleFinish/endTurn 走 `_settle_spot_capture` 落定；否则队伍一踩上去就
    被记成「已占领」，胜利判定会变成「到达 HQ 就胜利」。

    自 2026-11-22 起全部调用点已移除，占领统一在 Mission/endTurn 结算（用户口径：驻守≠占领）。
    """
    mid = _BATTLE.get("mission_id")
    if not mid or not spot_id:
        return
    for row in _BATTLE.get("spot_act_info") or []:
        if (int(row.get("spot_id") or 0) == int(spot_id)
                and int(row.get("enemy_team_id") or 0)):
            print("[battle] capture skipped spot %s (garrison remains)"
                  % spot_id, flush=True)
            return
    for sid, b, typ, _route, _enemy, _pkg in _map_spots(mid):
        if int(sid) != int(spot_id):
            continue
        if int(typ) in BATTLE_AP_SPOT_TYPES:
            bel = _battle_belong()
            if int(bel.get(int(sid), int(b))) != 1:
                bel[int(sid)] = 1
                # 记下「本场战斗中占领」的点位：win_spot 判定只认这个
                # （否则初始 belong=1 的 4 张图会在第一回合白送胜利）。
                captured = _BATTLE.setdefault("captured_spots", [])
                if int(sid) not in captured:
                    captured.append(int(sid))
                print("[battle] captured spot %s (type=%s)" % (sid, typ), flush=True)
        return


# 点位行上的己方单位字段（占领判定用；ally_instance_ids 另算）。
_BATTLE_PERSON_FIELDS = ("team_id", "sangvis_team_id", "vehicle_with_user_id")


def _spot_has_friendly_units(row):
    """点位行是否有己方单位（梯队 / 铁血 / 机甲 / 友军实例）。"""
    for key in _BATTLE_PERSON_FIELDS:
        if int(row.get(key) or 0):
            return True
    return bool(row.get("ally_instance_ids"))


def _merge_spot_row_into(dst, src):
    """把同点位的第二行并入 dst（队伍/敌/空行），列表键取并集。"""
    for key in _BATTLE_PERSON_FIELDS:
        if not int(dst.get(key) or 0) and int(src.get(key) or 0):
            dst[key] = int(src.get(key) or 0)
    for key in ("ally_instance_ids", "squad_instance_ids"):
        cur = list(dst.get(key) or [])
        for x in src.get(key) or []:
            if x not in cur:
                cur.append(x)
        dst[key] = cur
    # 敌队字段只补空，不覆盖已有敌队。
    for key in ("enemy_team_id", "enemy_instance_id", "boss_hp", "hostage_id",
                "hostage_hp", "hostage_max_hp", "enemy_ai", "enemy_ai_para"):
        if not dst.get(key) and src.get(key):
            dst[key] = src[key]
    # HP 系数取较大值（有敌队的一方为准）。
    for key in ("enemy_hp_percent", "hp_percent"):
        try:
            dst[key] = max(float(dst.get(key) or 0.0),
                           float(src.get(key) or 0.0))
        except (TypeError, ValueError):
            pass
    for key, v in src.items():
        if key in dst or v in (None, "", 0, 0.0, False):
            continue
        dst[key] = v
    # belong：任一行是我方就取 1（最终归属由 _settle_spot_capture 落定）。
    if _spot_row_belong(src.get("belong")) == 1:
        dst["belong"] = 1
    return dst


def _merge_spot_rows(rows):
    """按 spot_id 合并重复行（原地改 rows 并返回）。

    同点有**不同**己方单位（极端情况）时保留独立行；队伍行 + 敌行 /
    队伍行 + 空行则合并为一行，避免同点两行（计划 3.3）。
    """
    out = []
    first = {}
    for row in rows:
        try:
            sid = int(row.get("spot_id") or 0)
        except (TypeError, ValueError):
            sid = 0
        if not sid:
            out.append(row)
            continue
        cur = first.get(sid)
        if cur is None:
            first[sid] = row
            out.append(row)
            continue
        conflict = False
        for key in _BATTLE_PERSON_FIELDS:
            a = int(cur.get(key) or 0)
            b = int(row.get(key) or 0)
            if a and b and a != b:
                conflict = True
                break
        if conflict:
            out.append(row)
            continue
        _merge_spot_row_into(cur, row)
    rows[:] = out
    return rows


def _move_person_spot(rows, person_key, pid, frm, to):
    """把 `person_key=pid` 的行从 frm 搬到 to；目标已有行时并入（不重复建行）。

    计划 3.3：teamMove 把队伍字段并入目标点原有行（目标点是空行/敌行时尤为
    关键，否则同点会出现两行 SpotAction），同时**在出发点留一条空行**：队伍
    离开的点必须继续留在 spot_act_info 里，否则 `Mission/endTurn` 的
    `_settle_spot_capture` 看不到它（回合结束不判该点归属），
    `_all_enemy_cleared` 也会因为「该敌点没有行」永远返回 False。
    """
    pid = int(pid or 0)
    frm = int(frm or 0)
    to = int(to or 0)
    if not pid or not to:
        return False
    src = None
    for row in rows:
        if (int(row.get("spot_id") or 0) == frm
                and int(row.get(person_key) or 0) == pid):
            src = row
            break
    if src is None:
        return False
    if frm == to:
        # 原地「移动」（客户端不该发，但别在这里凭空多出一行同点位空行）。
        src["spot_id"] = to
        src["belong"] = _spot_row_belong(
            (_battle_belong() or {}).get(to, 0))
        return True
    # 出发点空行的归属：沿用该行移动前的 belong；行上没有这个键才退回运行时
    # 归属表，再取不到由 _spot_row_belong 归一为 3（中立）。必须在改 spot_id
    # 之前取，否则拿到的是目标点的值。
    raw_belong = src.get("belong")
    if raw_belong in (None, ""):
        raw_belong = (_battle_belong() or {}).get(frm, 3)
    frm_belong = _spot_row_belong(raw_belong)
    # 出发点空行：与 _fill_missing_spot_rows 的空点位行同构 —— 没有队伍、
    # 没有敌队，只保留点位自身的信息（人质/随机地格/补给/seed 等），这样
    # 客户端仍能画/点这一格，而 _spot_has_friendly_units 不会把它当成有队伍。
    left = dict(src)
    # 三类己方单位字段全清零（不只是 person_key）：`_spot_has_friendly_units`
    # 对三个字段逐一判非 0，留一个都会让出发点空行被当成「有队伍」。
    for key in _BATTLE_PERSON_FIELDS:
        left[key] = 0
    left["spot_id"] = frm
    left["belong"] = frm_belong
    left["enemy_team_id"] = 0
    left["enemy_instance_id"] = 0
    left["boss_hp"] = 0
    left["enemy_hp_percent"] = 0.0
    left["enemy_ai"] = 0
    left["enemy_ai_para"] = ""
    # 队伍随身走的实例列表也清掉，否则同一批 id 会同时挂在出发点和目标点两行，
    # 且 _spot_has_friendly_units 会把空行当「有队伍」。
    left["ally_instance_ids"] = []
    left["squad_instance_ids"] = []
    dst = None
    for row in rows:
        if row is src or int(row.get("spot_id") or 0) != to:
            continue
        if not int(row.get(person_key) or 0):
            dst = row
            break
        if int(row.get(person_key) or 0) == pid:
            dst = row
            break
    if dst is not None:
        # 保留目标点原来的归属（3=中立 / 2=敌方），交给 _settle_spot_capture
        # 判「非 1→1」；否则队伍行自带的 belong=1 会把占领变化吞掉。
        prev = _spot_row_belong(dst.get("belong"))
        src["spot_id"] = to
        _merge_spot_row_into(dst, src)
        dst["belong"] = prev
        # 出发点不留空位：把 src 原地换成出发点空行（不删行）。
        idx = next(i for i, r in enumerate(rows) if r is src)
        rows.remove(src)
        rows.insert(idx, left)
    else:
        # 目标点原本没有行：用运行时归属表（缺省按中立）作为旧值。
        src["spot_id"] = to
        src["belong"] = _spot_row_belong(
            (_battle_belong() or {}).get(to, 0))
        rows.append(left)
    return True


def _battle_settle_log(event, mid, endpoint, spots=None, result=""):
    """T0 可观测性：把进关/占领/合围/判胜/判负追加到 logs/battle_settle.log。

    格式（工作流 T0 契约，tools/battle_evidence.py 按此解析）：
      [YYYY-MM-DD HH:MM:SS] event=start|capture|surround|win|lose|enemy_move|enemy_capture
      mid=N turn=T endpoint=<触发端点> spots=[点位…] result=<结果/原因>
    只写文件、不改任何战斗状态；任何异常都被吞掉且只打一行 print，绝不影响
    业务（日志失败不能打断回合）。
    """
    try:
        if spots is None:
            spots = []
        norm = []
        for sid in spots:
            try:
                norm.append(int(sid))
            except (TypeError, ValueError):
                continue
        spots_text = "[" + ",".join(str(s) for s in norm) + "]"
        result_text = str(result if result not in (None, "") else "-")
        # key=value 解析按空白分词，result 里的空格换成下划线。
        result_text = "_".join(result_text.split())
        line = ("[%s] event=%s mid=%s turn=%s endpoint=%s spots=%s result=%s\n"
                % (time.strftime("%Y-%m-%d %H:%M:%S"), str(event),
                   int(mid or 0), int(_BATTLE.get("turn") or 0),
                   str(endpoint or "-"), spots_text, result_text))
        log_dir = os.path.join("logs")
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError:
            pass
        with open(os.path.join(log_dir, "battle_settle.log"), "a",
                  encoding="utf-8") as fh:
            fh.write(line)
    except Exception as _e:  # noqa: BLE001 —— 观测日志失败不阻断战斗
        print("[battle] settle log error: %s" % _e, flush=True)


def _capture_candidates(mid=None, rows=None):
    """「回合结束会占领」的点位候选：[(sid, old_belong, row)]（只算不改）。

    条件与 _settle_spot_capture 完全一致：有己方单位、无敌军守军、
    belong 不是 99/100。`_settle_spot_capture` 传真实 rows（merge 后落账）；
    `_note_pending_surround` 传 rows 副本，只做投影，不动真实行。
    """
    mid = int(mid or _BATTLE.get("mission_id") or 0)
    if rows is None:
        rows = _BATTLE.get("spot_act_info") or []
    if not rows:
        return []
    _merge_spot_rows(rows)
    out = []
    for row in rows:
        try:
            sid = int(row.get("spot_id") or 0)
        except (TypeError, ValueError):
            continue
        if not sid or not _spot_has_friendly_units(row):
            continue
        if int(row.get("enemy_team_id") or 0):
            continue
        old = _spot_row_belong(row.get("belong"))
        if old in (99, 100):
            continue
        out.append((sid, old, row))
    return out


def _settle_spot_capture(mid=None, endpoint="", queue_pending=True):
    """回合/移动后结算点位占领 → 本次「非 1 → 1」的 spot_id 列表。

    口径（计划 3.3）：先按 spot_id 合并 spot_act_info 行；有己方单位且
    归一后 belong 非 99/100 → belong=1，同步 `_battle_belong()`；只把
    「非 1→1」的点位追加 `captured_spots`（win_spot/1303 判定只认这些）。

    `queue_pending`：是否把 changed 追加到 pending_spot_change 供下一次
    Mission/startTurn 的 new_spot_change 补发。endTurn 传 False——它已经用
    change_belong1 在当场把归属变化发给客户端（RequestEndAllFriendTurnHandle
    → AnalysisDaySpot），再进 pending 会让下一次 startTurn 的 change_belong
    重复列出同一批点位（2026-12-14 实机：turn3 startTurn change_belong 同时
    列 90/91，90 是 endTurn 已应用的重复项）。迟到 teamMove 仍传默认 True：
    它的响应客户端不读归属，只能等 startTurn 补发。

    随机地格不特殊对待：随机事件与友军无关（见上方「随机地格」注释），
    客户端面板由 teamMove 响应的根键触发，不需要延迟占领。
    """
    mid = int(mid or _BATTLE.get("mission_id") or 0)
    rows = _BATTLE.get("spot_act_info") or []
    if not rows:
        return []
    bel = _battle_belong()
    # 恢复态类型保护：`captured_spots` / `pending_spot_change` 必须是 list
    # （battle_state.json 恢复/外部改写/旧版本残留都可能给 None）。取到非
    # list 时重建为 list —— 否则 append 抛异常会让占领结算整段失效，
    # 表现就是「回合结束前占领了、回合结束后 belong 没落账」。
    captured = _BATTLE.get("captured_spots")
    if not isinstance(captured, list):
        captured = []
        _BATTLE["captured_spots"] = captured
    changed = []
    for sid, old, row in _capture_candidates(mid):
        row["belong"] = 1
        bel[sid] = 1
        # 只认「行上原来的 belong 非 1」：部署时已在我方点上的队伍
        # （win_spot_start_occupied 守点图）不能算战斗中的占领，否则
        # startTurn 会立刻白送胜利。
        if old != 1:
            if sid not in captured:
                captured.append(sid)
            changed.append(sid)
    if changed:
        # 客户端唯一的增量归属变化消费入口是 `MissionAction::ReadChangeSpot`
        # （`DeploymentController::RequestStartTurnHandle` 0x181DD9B60 里
        # 0x181DD9D41 那一处 call），它读的是 new_spot_change；而
        # `RequestMoveTeamHandle` / `RequestBattleFinishHandle` 都不解析归属。
        # 2026-12-14 规格 C 节起，本函数在 Mission/endTurn（以及 endTurn 之后
        # 才补报的迟到 teamMove）结算：
        #   · endTurn 传 queue_pending=False —— 它当场用 change_belong1 经
        #     RequestEndAllFriendTurnHandle → AnalysisDaySpot 把归属变化发给
        #     客户端，不能再进 pending，否则下一次 startTurn 的 change_belong
        #     会重复列出同一批点位（实机 turn3 同时列 90/91，90 无变化）；
        #   · 迟到 teamMove 传默认 True —— 它的响应客户端不读归属，只能攒到
        #     下一次 startTurn 补发（历史现场：打赢敌方机场后点位一直不变蓝，
        #     2026-11-21 用户复报）。
        if queue_pending:
            pend = _BATTLE.setdefault("pending_spot_change", [])
            for sid in changed:
                if sid not in pend:
                    pend.append(sid)
        print("[battle] capture settle mid=%s spots=%s" % (mid, changed), flush=True)
        _battle_settle_log("capture", mid, endpoint, changed, "-")
    return changed


def _night_capture_rows(spots, belong=1):
    """night_spots 的占领变化行；belong 必须是字符串（见 _night_spots）。

    夜战图的归属重画**只有** `AnalysisNightSpots` 一条通道（白天图才有
    change_belong/AnalysisDaySpot），所以任何易手（我方 1 / 敌方 2 / 中立 3）
    都必须走这里。`belong` 参数让合围的敌方易手（`_settle_surround` 的
    enemy_hit）也能下发——旧实现恒发 "1"，把敌方夺点画成我方蓝色。
    """
    out = []
    bel = str(_spot_row_belong(belong))
    for sid in spots or []:
        try:
            sid = int(sid or 0)
        except (TypeError, ValueError):
            continue
        if sid:
            out.append({"spot_id": sid, "belong": bel})
    return out


# 补给点类型 = 机场 / 指挥部（GFL 口径：梯队停在己方机场或指挥部上，回合结束
# 自动补满弹药与口粮，免费、不扣仓库资源）。与 AP 上限同源（BATTLE_AP_SPOT_TYPES）。
BATTLE_SUPPLY_SPOT_TYPES = (1, 3, 7)


def _auto_supply_on_supply_spots(mid=None):
    """回合结束：停在**己方**机场/指挥部上的梯队自动补给 → 被补给的 team_id 列表。

    为什么需要（2026-11-25 第 9 轮）：GFL 官方口径里机场/指挥部就是补给点，
    梯队走上去即补满弹药口粮。本地移植此前只实现了 `Mission/supplyTeam`（由
    客户端 UI 主动发），但实机日志证明 90001 上客户端**从不发** supplyTeam
    （设备 requests.log 里 29 次 supplyTeam 全部是 mid=5、target 3/4、spot 88；
    90001 一次都没有），关卡内也没有补给按钮 —— 于是服务端 L1 弹药只减不增，
    连续作战到第 5 战必判负（C5b 的实机卡点）。这里把「站上补给点即补给」
    做成服务端底层机制，不依赖客户端是否发请求，也不依赖某个 UI 入口。

    通用性：
      · 判定用 **点位类型 + 运行时归属**（`_map_spots` 的 type 列 +
        `_battle_belong()`），不写死任何 mission_id / 点位 id / 路径；
      · 补给对象 = 该点位上所有己方梯队（team_id / sangvis_team_id /
        vehicle_with_user_id 任一非 0），按 team_id 走 `_supply_deployed_teams`
        同款常量（弹药→GUN_SUPPLY_AMMO、口粮→GUN_SUPPLY_MRE，幂等）；
      · 只补**己方**点（belong==1）：踩在敌方机场上不补给（与占领口径一致：
        先清敌+回合结束落成 belong=1，下个回合结束才补给）；
      · 铁血/机甲没有枪行，`_supply_deployed_teams` 自然无操作。

    返回被补给过的 team_id 列表（供调用方打日志/取证）。
    """
    mid = int(mid or _BATTLE.get("mission_id") or 0)
    if not mid:
        return []
    spots = _map_spots(mid)
    if not spots:
        return []
    supply_spots = {int(sid) for sid, _b, typ, _r, _e, _p in spots
                    if int(typ) in BATTLE_SUPPLY_SPOT_TYPES}
    if not supply_spots:
        return []
    bel = _battle_belong()
    # 本模块的补给实现（_supply_deployed_teams）在 battle_settle 里；这里延迟
    # 导入避免循环依赖（battle_settle 顶部 import battle）。
    try:
        from handlers_impl.battle_settle import _supply_deployed_teams
    except Exception:  # noqa: BLE001 —— 取不到补给实现就不补，不影响战斗
        return []
    done = []
    for row in _BATTLE.get("spot_act_info") or []:
        try:
            sid = int(row.get("spot_id") or 0)
        except (TypeError, ValueError):
            continue
        if sid not in supply_spots:
            continue
        if _spot_row_belong(bel.get(sid, 0)) != 1:
            continue
        tid = int(row.get("team_id") or 0)
        if not tid or tid in done:
            continue
        _supply_deployed_teams([tid])
        done.append(tid)
    if done:
        print("[battle] auto supply on supply spots mid=%s teams=%s"
              % (mid, done), flush=True)
    return done



def _night_spots_state(mid):
    """夜战图的**全量** night_spots（运行时归属真值，幂等重画）。

    与 `_night_spots(mid, spot_id)` 的区别只在调用意图：本函数用于
    startTurn / startEnemyTurn / endTurn / battleFinish 这类「回合态同步」
    端点，把整图当前归属一次性推给客户端。夜战客户端对 night_spots 的消费
    是 `set_belong` + `UpdateColor`（`AnalysisNightSpots` 0x20c85c0），
    幂等且无演出副作用，重复下发安全。

    为什么必须全量而不是只发增量：增量只能表达「本次新变 1」的点，
    而 (a) 合围的敌方易手是 2、(b) 客户端重连/重画时可能整图刷新。
    只要有一条通道读 5002 静态列，已占领的点就会回弹（本轮实机根因）。
    全量下发让「服务端账本 = 客户端显示」在任意回合都成立。
    """
    return _night_spots(int(mid or 0), int(_BATTLE.get("spot_id") or 0))


def _surround_hits(mid, bel=None):
    """按给定/当前 belong + route 计算下一次回合开始会易手的合围点（只算不改）。

    返回 `(enemy_hit, friendly_hit)`；敌优先，规则与 _settle_surround 同源。
    `_settle_surround` 用真实 belong；`_note_pending_surround` 传入
    “下一次 startTurn 先 capture 后”的投影 belong，保证 snapshot 与真正结算一致。
    """
    enemy_hit = []
    friendly_hit = []
    rows = _BATTLE.get("spot_act_info") or []
    routes = _map_spot_routes(mid) if mid else {}
    if not rows or not routes:
        return enemy_hit, friendly_hit
    if bel is None:
        bel = _battle_belong()
    norm = {int(sid): _spot_row_belong(bel.get(int(sid), 0))
            for sid in routes}
    for sid in sorted(routes):          # 敌优先
        sid = int(sid)
        if norm.get(sid) in (1, 2):
            continue
        nb = routes.get(sid) or ()
        if nb and all(norm.get(int(n)) == 2 for n in nb):
            norm[sid] = 2
            enemy_hit.append(sid)
    for sid in sorted(routes):          # 再我方合围（可夺取敌方据点 2→1）
        sid = int(sid)
        if norm.get(sid) == 1:
            continue
        nb = routes.get(sid) or ()
        if nb and all(norm.get(int(n)) == 1 for n in nb):
            norm[sid] = 1
            friendly_hit.append(sid)
    return enemy_hit, friendly_hit


def _capture_projection(mid):
    """下一次 startTurn 前的 belong 投影（副本）：模拟 endTurn 先结算占领。

    2026-12-14 规格 C 节起，梯队占领唯一结算点是 Mission/endTurn；battleFinish
    到下一次 startTurn 之间必然经过 endTurn，因此这里仍按
    `_capture_candidates` 把「endTurn 将归一为 1」的点位投影进副本；只改副本，
    不动账本。startTurn 自身不再 capture（只 flush pending + 合围）。
    """
    bel = dict(_battle_belong())
    rows_copy = [dict(r) for r in (_BATTLE.get("spot_act_info") or [])]
    for sid, _old, _row in _capture_candidates(mid, rows_copy):
        bel[int(sid)] = 1
    return bel


def _note_pending_surround(mid):
    """T4：battleFinish 后**只登记**待结算的合围态势，不在本回合应用。

    下一次 startTurn 的顺序是「endTurn 已 capture → startTurn flush pending →
    _settle_surround」，这里用 endTurn-capture 投影后的副本算合围，因此快照与
    下一次 startTurn 真正会结算的点位一致。**不修改任何 belong /
    captured_spots / 行**；不打印“预测”日志，startTurn 只在对账不一致时打
    诊断，可信结论以 _settle_surround 为准。玩家在 battleFinish 之后又移动
    时快照会过期（只影响这行诊断，不影响结算）。
    """
    proj_bel = _capture_projection(mid)
    enemy_hit, friendly_hit = _surround_hits(mid, proj_bel)
    hit = sorted(set(enemy_hit) | set(friendly_hit))
    _BATTLE["pending_surround"] = hit
    return hit


def _settle_surround(mid, endpoint=""):
    """回合级「合围」归属结算：某点全部邻居都属于同一方 → 该点易手给该方。

    邻接表 = STC 5002 的 route 列（server/data/map_spots.json 第 4 列，逗号
    分隔的 spot_id），经 `_map_spot_routes(mid)` 读取，与 `_route_reachable`
    等既有用法同口径。

    规则：
      · 敌优先：先算敌方合围，再算我方合围；
      · 敌方合围轮：belong in (1,2) 跳过 —— 敌方点已是 2 无需动，我方点 1
        受保护：**belong==1 永不被敌方合围改写成 2**（`_mission_lose_check`
        的 hq_lost 分支按「我方指挥部 belong != 1」判负，1→2 会直接误判失败）；
      · 我方合围轮：仅 belong==1 跳过 —— **我方合围可夺取敌方据点（2→1，
        包围占领）**；
      · **易手点的守军随点位消失**：我方合围把点位从 2/3 改成 1 时，该点的
        敌方守军字段（enemy_team_id / enemy_instance_id / boss_hp /
        enemy_hp_percent / hp_percent）一并清零。依据（2026-12-12 第 2 轮
        V5 复测 + 用户定案 R3/R4）：
          - 客户端包围占领演出按 belong 重画，敌队图标随 belong=1 消失
            （r1_m11_recheck：159 合围后像素 blue 26% / red 0%）；服务端若
            保留 enemy_team_id，就出现「belong=1 + 有守军」的自相矛盾状态，
            且 `_mission_win_check3` 的 garrison 分支会把已归我方的敌方指挥部
            判成「未占领」，与用户规则「敌方指挥部已归我方 = 胜利」冲突。
          - 清零后同一 `Mission/startTurn` 里的 `_mission_win_check3` 因
            `friendly_hit` 已并入 captured_spots 而返回 True(captureHQ)，
            实现「先合围、后判胜」。
          - 不计入 enemy_kills / 击杀数：合围是包围占领而不是战斗歼灭，
            原版结算的「歼灭敌人」只统计 battleFinish 的击破；这里只清
            点位行上的守军字段。
        与 `mission_battle_finish` 的 enemy_died 分支清敌字段集同构。
      · 结果同步进 `_BATTLE["spot_act_info"]`（客户端 SpotAction 按行内 belong
        画色，DeploymentSpotController::UpdateColor 0x2861524 是唯一被无条件
        消费的归属通道）。

    返回 `(enemy_hit, friendly_hit)`，供调用方拼 change_belong1 /
    change_belong2（object{点位id字符串: int归属}，AnalysisDaySpot 0x20c74d4
    实证）。

    合围只在回合开始（Mission/startTurn）结算并随 change_belong 下发：
    RequestStartTurnHandle 读 change_belong → AnalysisDaySpot（重画+演出）；
    客户端在同一次 startTurn 响应里把结算面板也排进演出队列（反汇编
    0x20c6c34 AnalysisDaySpot → 0x20c6eb0 AnalysisMissionResult → 0x20c6fc0
    AddAndPlayPerformance），因此合围演出先播、结算面板后出。
    Mission/startEnemyTurn、endEnemyTurn、endTurn、teamMove、battleFinish
    都不结算合围；battleFinish 只用 _note_pending_surround 登记待结算态势。
    """
    enemy_hit, friendly_hit = _surround_hits(mid)
    hit = set(enemy_hit) | set(friendly_hit)
    if hit:
        rows = _BATTLE.get("spot_act_info") or []
        bel = _battle_belong()
        for sid in enemy_hit:
            bel[int(sid)] = 2
        for sid in friendly_hit:
            bel[int(sid)] = 1
        friendly_set = set(int(s) for s in friendly_hit)
        for row in rows:
            try:
                rid = int(row.get("spot_id") or 0)
            except (TypeError, ValueError):
                continue
            if rid in hit:
                row["belong"] = _spot_row_belong(bel.get(rid, 0))
                if rid in friendly_set:
                    # 合围易手点 = 直接归我方，敌方守军随点位一并消失。
                    # 字段集与 mission_battle_finish 的 enemy_died 分支同构；
                    # 不计入 enemy_kills（合围是包围占领，不是战斗歼灭）。
                    row["enemy_team_id"] = 0
                    row["enemy_instance_id"] = 0
                    row["boss_hp"] = 0
                    row["enemy_hp_percent"] = 0.0
                    row["hp_percent"] = 0.0
                    row["enemy_ai"] = 0
                    row["enemy_ai_para"] = ""
        print("[battle] surround settle mid=%s enemy=%s friendly=%s"
              % (mid, enemy_hit, friendly_hit), flush=True)
        _battle_settle_log("surround", mid, endpoint, hit, "-")
    return enemy_hit, friendly_hit


_ENEMY_AI_CACHE = {}


def _enemy_team_ai(team_id):
    """enemy_team_id → (ai, ai_content)。

    数据源 = STC 5035（StcEnemy_team）。列名映射见
    tools/gen_mission_battle_tables.py：col10=ai、col11=ai_content（推断，
    与逆向结果「791701/791702 的 ai=0、ai_content 为空」一致）。
    缺表/查不到回 (0, "")，与原硬编码行为一致。
    """
    tid = str(int(team_id or 0))
    if tid in _ENEMY_AI_CACHE:
        return _ENEMY_AI_CACHE[tid]
    ai, para = 0, ""
    for r in _stc_objs("5035"):
        try:
            if str(r[0]) == tid:
                ai = int(r[10] or 0)
                para = str(r[11] or "")
                break
        except (IndexError, TypeError, ValueError):
            continue
    _ENEMY_AI_CACHE[tid] = (ai, para)
    return ai, para


def _spot_row_belong(value):
    """spot_act_info.belong 归一（J1 计划模式白格）。

    `DeploymentSpotController::UpdateColor`(0x2861524) 只对 `belong<=3`
    走颜色表，`>3` 仅在 0x63(99)/0x64(100) 有分支，其余（含 0）落回
    `Color.white`。因此：
      · 1/2/3 原样下发；
      · 99/100 是客户端显式分支（与 `SpotAction::get_CannotSee` 的
        BelongHide/BelongIgnore 命名对应，inferred），保留，避免把隐藏点
        强制画成可点格；
      · 0 与其它未识别值（5002 数据里还有 33）归一为 3（中立），消除白格。
    """
    try:
        b = int(value)
    except (TypeError, ValueError):
        return 3
    if b in (1, 2, 3, 99, 100):
        return b
    return 3


# ---------------------------------------------------------------- 敌方 AI / 运行时位置账本（规格 A2）
# 运行时唯一真源 = _BATTLE["spot_act_info"]；敌方实例身份 = enemy_instance_id
# （初值 = 初始点位 id，移动后保持不变），enemy_team_id 只是模板/组 id。
_ENEMY_ROW_FIELDS = ("enemy_team_id", "enemy_instance_id", "boss_hp",
                     "enemy_hp_percent", "enemy_ai", "enemy_ai_para")


def _battle_runtime_active(mid):
    """本场战斗是否已激活运行时账本（A2.2 口径）。

    激活条件 = `_BATTLE["mission_id"] == mid` 且 `spot_act_info` 非空。
    静态初始化（mission_start 构造初始行）前必须把账本置为非激活，否则
    重进同一 mid 会读到上一局移动后的残留位置。
    """
    try:
        mid = int(mid or 0)
    except (TypeError, ValueError):
        return False
    if not mid:
        return False
    try:
        cur = int(_BATTLE.get("mission_id") or 0)
    except (TypeError, ValueError):
        cur = 0
    return cur == mid and bool(_BATTLE.get("spot_act_info"))


def _runtime_enemy_instances(mid):
    """运行时账本里的存活敌方实例；非激活返回 None。

    每项 {"row": 行对象, "iid": enemy_instance_id, "spot": 当前位置,
    "team": enemy_team_id}。行上 enemy_team_id=0 表示已击破/已移走，不进入
    枚举（因此不会复活）。
    """
    if not _battle_runtime_active(mid):
        return None
    out = []
    for row in _BATTLE.get("spot_act_info") or []:
        if not isinstance(row, dict):
            continue
        try:
            sid = int(row.get("spot_id") or 0)
            team = int(row.get("enemy_team_id") or 0)
        except (TypeError, ValueError):
            continue
        if not sid or not team:
            continue
        try:
            iid = int(row.get("enemy_instance_id") or 0) or sid
        except (TypeError, ValueError):
            iid = sid
        out.append({"row": row, "iid": iid, "spot": sid, "team": team})
    return out


def _enemy_row_ai_values(row, team):
    """行内 enemy_ai/enemy_ai_para（缺键时查 5035 静态表）。"""
    if isinstance(row, dict) and ("enemy_ai" in row or "enemy_ai_para" in row):
        try:
            ai = int(row.get("enemy_ai") or 0)
        except (TypeError, ValueError):
            ai = 0
        return ai, str(row.get("enemy_ai_para") or "")
    return _enemy_team_ai(team)


def _enemy_ai_for_instance(row, team):
    """敌方实例移动/下发的 (ai, ai_content)。

    A1.3 的真源 = STC 5035 的 ai/ai_content（`_enemy_team_ai(team_id)`）。
    静态表查不到时退回运行时行内字段（兼容只构造了行对象的场景）。
    """
    ai, para = _enemy_team_ai(team)
    if ai or str(para or "").strip():
        return ai, para
    return _enemy_row_ai_values(row, team)


def _enemy_row_hp_percent(row):
    """行上敌人血量系数；缺失时按 GF_WEAK_ENEMY 口径回 1.0 / 0.02。"""
    try:
        val = float((row or {}).get("enemy_hp_percent"))
        if val > 0:
            return val
    except (TypeError, ValueError, AttributeError):
        pass
    return 0.02 if os.environ.get("GF_WEAK_ENEMY", "0") == "1" else 1.0


def _enemy_ai_route_points(ai_content):
    """101/201 的 ai_content 巡逻路线 → [spot_id...]。

    逗号分隔；201 末尾的 `|6400000` 一类后缀只取 `|` 前部分。
    非正整数/空项忽略。
    """
    out = []
    for raw in str(ai_content or "").split(","):
        token = raw.split("|", 1)[0].strip()
        if not token.isdigit():
            continue
        val = int(token)
        if val > 0:
            out.append(val)
    return out


def _enemy_route_successor(ai_content, current, previous=None):
    """101/201：按进入当前点的边区分路线中的重复点；无合法下一项回 0。

      · 无来路时按首次出现取下一跳，走完闭环后从首项继续；
      · current 不在路线 / 已是路线末项 / 下一项等于自身 → 0（原地不动）。
    """
    try:
        cur = int(current)
    except (TypeError, ValueError):
        return 0
    pts = _enemy_ai_route_points(ai_content)
    try:
        idx = pts.index(cur)
    except ValueError:
        return 0
    if previous and pts.count(cur) > 1:
        # A,B,A,C,A：从 B 回到 A 后应去 C，从 C 回到 A 才重启闭环。
        for i in range(1, len(pts)):
            if pts[i - 1] == previous and pts[i] == cur:
                idx = 0 if i == len(pts) - 1 and pts[0] == cur else i
                break
    if idx + 1 >= len(pts):
        return 0
    nxt = pts[idx + 1]
    return nxt if nxt and nxt != cur else 0


def _enemy_undirected_routes(routes, map_ids=None):
    """5002 route → 无向邻接表（只在已知点位集合 map_ids 内建边）。

    A2.2 103 的 BFS 口径：5002.route 常按单向存储（mission_team_move
    0x... 也把反向边当相邻），这里统一按「邻接」无向建边，避免方向差异
    改变最近点/首跳。
    """
    if map_ids is None:
        map_ids = set()
        for k in (routes or {}):
            try:
                map_ids.add(int(k))
            except (TypeError, ValueError):
                continue
    out = {int(s): set() for s in map_ids}
    for raw_sid, nbs in (routes or {}).items():
        try:
            sid = int(raw_sid)
        except (TypeError, ValueError):
            continue
        if sid not in out:
            continue
        for raw_n in nbs or ():
            try:
                nxt = int(raw_n)
            except (TypeError, ValueError):
                continue
            if nxt not in out or nxt == sid:
                continue
            out[sid].add(nxt)
            out[nxt].add(sid)
    return out


def _clear_enemy_fields(row):
    """清空点位行的敌方字段（A2.1 清理集合）。"""
    if not isinstance(row, dict):
        return
    row["enemy_team_id"] = 0
    row["enemy_instance_id"] = 0
    row["boss_hp"] = 0
    row["enemy_hp_percent"] = 0.0
    row["hp_percent"] = 0.0
    row["enemy_ai"] = 0
    row["enemy_ai_para"] = ""


def _ensure_enemy_spot_row(rows, mid, sid):
    """取 / 补 sid 的点位行（只补空点位行，不覆盖已有行）。"""
    try:
        sid = int(sid)
    except (TypeError, ValueError):
        return None
    for row in rows:
        try:
            if int(row.get("spot_id") or 0) == sid:
                return row
        except (TypeError, ValueError):
            continue
    bel_map = _battle_belong() or {}
    if sid in bel_map:
        static_bel = bel_map.get(sid)
    else:
        static_bel = 0
        for rsid, b, _typ, _route, _enemy, _pkg in _map_spots(mid):
            if int(rsid) == sid:
                static_bel = b
                break
    row = {
        "spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
        "vehicle_with_user_id": 0, "enemy_team_id": 0,
        "enemy_instance_id": 0, "boss_hp": 0,
        "enemy_hp_percent": 0.0, "enemy_ai": 0, "enemy_ai_para": "",
        **_spot_hostage_fields(mid, sid),
        "belong": _spot_row_belong(static_bel),
        "supply_count": 0, "fix_count": 0,
        "if_random": _spot_if_random(mid, sid),
        "ally_instance_ids": [], "squad_instance_ids": [],
        "seed": _battle_seed(),
    }
    rows.append(row)
    return row


def _guard_home(mid, inst, instances):
    """新局按实例记出生点。旧局只有初始点、模板和实例身份都能对上才回填。"""
    iid, spot, team = inst["iid"], inst["spot"], inst["team"]
    homes = _BATTLE.get("guard_home")
    if "guard_home" in _BATTLE:
        # 已建账后首次出现在战场的实例（含击破后复用的 iid），以生成点为准。
        home = _fi_int(homes.get(str(iid))) if isinstance(homes, dict) else 0
        return home if home > 0 else spot
    if (iid <= 0 or _fi_int(inst["row"].get("enemy_instance_id")) != iid
            or _map_spot_enemy_team(mid, iid) != team
            or sum(x["iid"] == iid for x in instances) != 1):
        return spot
    dead = {_fi_int(x) for x in _BATTLE.get("ach_killed_enemy_iids") or []}
    if iid in dead:
        return spot
    # 同模板可能另有守卫阵亡。击杀实例记录不全时才按模板保守退回。
    if any(_fi_int(x) == team for x in _BATTLE.get("killed_enemy_teams") or []):
        if not dead or len(dead) != _fi_int(_BATTLE.get("enemy_kills")):
            return spot
    return iid


def _guard_next_hop(adj, spot, home, radius, friendly_spots, other_enemy):
    """静态范围只筛目标。实际首跳从当前位置算，区内有目标但堵路时等待。"""
    if radius <= 0 or spot in friendly_spots or home not in adj:
        return 0
    goals = set()
    if friendly_spots:
        area = {home}
        edge = {home}
        for _ in range(radius):
            edge = {n for sid in edge for n in adj[sid]} - area
            if not edge:
                break
            area.update(edge)
        goals = friendly_spots & area
    if not goals:
        if spot == home:
            return 0
        return _route_next_hop(adj, spot, {home}, blocked=other_enemy | friendly_spots)
    # 区外我方点也不能穿过。区内我方点只作终点，相邻时不覆盖。
    hop = _route_next_hop(adj, spot, goals, blocked=other_enemy | (friendly_spots - goals))
    return 0 if hop in friendly_spots else hop


def _enemy_move_turn(mid, endpoint="Mission/startEnemyTurn", *, persist=True):
    """Mission/startEnemyTurn：每个存活敌方实例至多走一步（返回 enemy_move）。

    口径（规格 A2.2）：
      · 101/201 按 ai_content 路线下一项；不要求与 5002.route 邻接
        （ ai_content 本身就是路线）；current 不在路线 / 末项 / 下一项越界
        或已被占 → 原地不动（不跳过、不穿占位）；
      · 103 沿无向 route 邻接 BFS 到最近的非敌占（belong != 2）、无己方单位、
        无其它敌方点位，走第一跳；目标/中转都排除被占点（己方或其它敌方），
        顺序按 enemy_instance_id 升序，已规划的占位实时写入，冲突时确定性地
        找次近可达目标，找不到则原地不动；
      · 102/202 按守点和配置半径筛选目标，追近一步、相邻停下；
        区内没有我方单位时逐步归位。其余 AI 不动。
      · 只改行上敌方字段（旧行清空、目标行写入，保留 iid），不动 belong。
    """
    try:
        mid = int(mid or 0)
    except (TypeError, ValueError):
        return []
    if not mid:
        return []
    runtime = _runtime_enemy_instances(mid)
    if runtime is None:
        return []
    if not runtime:
        _BATTLE["enemy_turn_moves"] = {}
        _BATTLE["guard_home"] = {}
        return []
    rows = _BATTLE.get("spot_act_info") or []
    spot_rows = {}
    friendly_spots = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            sid = int(row.get("spot_id") or 0)
        except (TypeError, ValueError):
            continue
        if not sid:
            continue
        if sid not in spot_rows:
            spot_rows[sid] = row
        if _spot_has_friendly_units(row):
            friendly_spots.add(sid)
    raw_routes = _map_spot_routes(mid) or {}
    map_ids = set()
    for k in raw_routes.keys():
        try:
            map_ids.add(int(k))
        except (TypeError, ValueError):
            continue
    if not map_ids:
        for r in _map_spots(mid) or []:
            try:
                map_ids.add(int(r[0]))
            except (TypeError, ValueError, IndexError):
                continue
    valid_ids = set(map_ids) | set(spot_rows.keys())
    adj = _enemy_undirected_routes(raw_routes, valid_ids)
    bel = _battle_belong() or {}
    last_moves = _BATTLE.get("enemy_turn_moves") or {}
    instances = sorted(runtime, key=lambda x: (int(x["iid"]), int(x["spot"])))
    initial_spots = {}
    for inst in instances:
        initial_spots[str(inst["iid"])] = int(inst["spot"])
    # 只沿用仍在战场的守卫，不把移动清源、夜战投影或出兵提示当成生死事件。
    guard_home = {}
    moves = []
    for inst in instances:
        iid = int(inst["iid"])
        spot = int(inst["spot"])
        row = inst["row"]
        team = int(inst["team"])
        eai, epara = _enemy_ai_for_instance(row, team)
        other_enemy = {int(x["spot"]) for x in instances if x is not inst}
        target = 0
        if eai in (101, 201):
            last = last_moves.get(str(iid), {})
            previous = (last.get("patrol_from", last.get("from"))
                        if last.get("to") == spot else None)
            nxt = _enemy_route_successor(epara, spot, previous)
            if (nxt and nxt != spot and nxt in valid_ids
                    and nxt not in friendly_spots and nxt not in other_enemy):
                target = int(nxt)
            elif nxt and previous and previous != spot:
                # 阻挡时保留最后一条入边，本回合夜战投影仍须 from == to。
                inst["patrol_from"] = previous
        elif eai in (102, 202):
            home = _guard_home(mid, inst, instances)
            guard_home[str(iid)] = home
            radius = _fi_int(epara.partition("|")[0] if eai == 202 else epara)
            target = _guard_next_hop(adj, spot, home, radius, friendly_spots, other_enemy)
        elif eai == 103:
            goals = set()
            for sid in valid_ids:
                if sid == spot:
                    continue
                if _spot_row_belong(bel.get(int(sid), 0)) == 2:
                    continue
                if sid in friendly_spots or sid in other_enemy:
                    continue
                goals.add(int(sid))
            if goals:
                blocked = set(friendly_spots) | set(other_enemy)
                hop = _route_next_hop(adj, spot, goals, blocked=blocked)
                if (hop and hop != spot and hop in valid_ids
                        and hop not in friendly_spots
                        and hop not in other_enemy):
                    target = int(hop)
        if not target or target == spot:
            continue
        target_row = spot_rows.get(target)
        if target_row is None:
            target_row = _ensure_enemy_spot_row(rows, mid, target)
            if target_row is None:
                continue
            spot_rows[target] = target_row
        src_copy = dict(row) if isinstance(row, dict) else {}
        _clear_enemy_fields(row)
        ehp = _enemy_row_hp_percent(src_copy)
        try:
            boss_hp = int(src_copy.get("boss_hp") or 0)
        except (TypeError, ValueError):
            boss_hp = 0
        target_row["enemy_team_id"] = team
        target_row["enemy_instance_id"] = iid
        target_row["boss_hp"] = boss_hp
        target_row["enemy_hp_percent"] = ehp
        target_row["enemy_ai"] = int(eai)
        target_row["enemy_ai_para"] = str(epara)
        inst["spot"] = target
        # 人质字段随点位（静态表 hostage_info 在目标行上），不复制源点/不改写。
        tf = _spot_hostage_fields(mid, target)
        try:
            hid = int(target_row.get("hostage_id")
                      if "hostage_id" in target_row else tf.get("hostage_id"))
        except (TypeError, ValueError):
            hid = 0
        try:
            hhp = int(target_row.get("hostage_hp")
                      if "hostage_hp" in target_row else tf.get("hostage_hp"))
        except (TypeError, ValueError):
            hhp = 0
        moves.append({
            "enemy_instance_id": iid,
            "enemy_team_id": team,
            "from_spot_id": spot,
            "to_spot_id": target,
            "hp_percent": float(ehp),
            "hostage_id": hid,
            "hostage_hp": hhp,
            "squad_instance_id": 0,
        })
    move_map = {}
    for inst in instances:
        iid = str(inst["iid"])
        move_map[iid] = {
            "from": int(initial_spots.get(iid, inst["spot"])),
            "to": int(inst["spot"]),
        }
        if "patrol_from" in inst:
            move_map[iid]["patrol_from"] = inst["patrol_from"]
    _BATTLE["enemy_turn_moves"] = move_map
    _BATTLE["guard_home"] = guard_home
    if moves:
        print("[battle] enemy move mid=%s moves=%s"
              % (mid, [(m["enemy_instance_id"], m["from_spot_id"],
                        m["to_spot_id"]) for m in moves]), flush=True)
        _battle_settle_log("enemy_move", mid, endpoint,
                           [m["to_spot_id"] for m in moves], "move")
        if persist:
            _persist_battle()
    return moves


def _enemy_capture_settle(mid, endpoint="Mission/endEnemyTurn"):
    """Mission/endEnemyTurn：所有带守军点位 belong→2，返回本次变化点位。"""
    try:
        mid = int(mid or 0)
    except (TypeError, ValueError):
        return []
    if not mid:
        return []
    rows = _BATTLE.get("spot_act_info") or []
    bel = _battle_belong() or {}
    enemy_sids = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            sid = int(row.get("spot_id") or 0)
            eteam = int(row.get("enemy_team_id") or 0)
        except (TypeError, ValueError):
            continue
        if sid and eteam:
            enemy_sids.add(sid)
    changed = []
    for sid in sorted(enemy_sids):
        old = _spot_row_belong(bel.get(sid, 0))
        if old != 2:
            changed.append(sid)
        bel[sid] = 2
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            sid = int(row.get("spot_id") or 0)
        except (TypeError, ValueError):
            continue
        if sid in enemy_sids:
            row["belong"] = 2
    if changed:
        print("[battle] enemy capture settle mid=%s spots=%s"
              % (mid, changed), flush=True)
    _battle_settle_log("enemy_capture", mid, endpoint, changed, "capture")
    _persist_battle()
    return changed


def _enemy_spot_rows(mid):
    """敌方单位 → spot_act_info 行（STC 5002 里带 enemy_team_id 的点位）。

    客户端**不从独立键读敌队**（白天路径）：`RequestStartMissionHandle` 末尾
    (0x209c19c) 调 `DeploymentController::CheckStartMissionEnemyData`(0x209e7a4)，
    后者**重读响应里的 spot_act_info**，逐行取 spot_id / enemy_team_id /
    enemy_instance_id(Long) / boss_hp / enemy_hp_percent(Float) / enemy_ai /
    enemy_ai_para / belong / hostage_* / supply_count，然后
    `new EnemyTeam(instanceId, teamId, ...)` 把敌队挂到点位上。
    行内字段落到 `SpotAction::UpdateInfo`(0x337b5e0) 的槽：
    team_id→+0x18 / enemy_team_id→+0x24 / enemy_instance_id→+0x28(Long) /
    belong→set_belong / seed→+0x68。

    `enemy_instance_id` 取**点位 id**（本图唯一、非 0）——`DeploymentSpotController::
    CheckTeam` 的匹配谓词就是 `spot[0x118][0x28] == enemyTeam[0x20]`
    （b__119_0 反汇编：cmp x19,x8 → cset eq）。
    敌队明细（成员/等级/血量）客户端自己查 stcEnemy_teamList/stcEnemy_in_teamList。
    """
    # A2.2：本场战斗激活时以运行时账本为唯一真源（保留移动后的位置与
    # 初始 enemy_instance_id），不能再用静态 5002 枚举覆盖/复活已击破点。
    runtime = _runtime_enemy_instances(mid)
    if runtime is not None:
        out = []
        bel_map = _battle_belong() or {}
        for inst in sorted(runtime, key=lambda x: (int(x["iid"]), int(x["spot"]))):
            row = dict(inst["row"]) if isinstance(inst["row"], dict) else {}
            sid = int(inst["spot"])
            team = int(inst["team"])
            iid = int(inst["iid"])
            eai, epara = _enemy_ai_for_instance(inst["row"], team)
            tf = _spot_hostage_fields(mid, sid)
            row.update({
                "spot_id": sid,
                "team_id": int(row.get("team_id") or 0),
                "sangvis_team_id": int(row.get("sangvis_team_id") or 0),
                "vehicle_with_user_id": int(row.get("vehicle_with_user_id") or 0),
                "enemy_team_id": team,
                "enemy_instance_id": iid,
                "boss_hp": int(row.get("boss_hp") or 0),
                "enemy_hp_percent": _enemy_row_hp_percent(inst["row"]),
                "enemy_ai": eai,
                "enemy_ai_para": epara,
                "belong": _spot_row_belong(
                    row.get("belong", bel_map.get(sid, 0))),
            })
            for k, v in tf.items():
                row.setdefault(k, v)
            row.setdefault("supply_count", 0)
            row.setdefault("fix_count", 0)
            row.setdefault("if_random", _spot_if_random(mid, sid))
            row.setdefault("ally_instance_ids", [])
            row.setdefault("squad_instance_ids", [])
            row.setdefault("seed", _battle_seed())
            out.append(row)
        return out
    rows = []
    for sid, bel, _typ, _route, eteam, _pkg in _map_spots(mid):
        eteam = int(eteam or 0)
        if not eteam:
            continue
        eai, epara = _enemy_team_ai(eteam)
        rows.append({
            "spot_id": int(sid), "team_id": 0, "sangvis_team_id": 0,
            "vehicle_with_user_id": 0,
            "enemy_team_id": eteam,
            "enemy_instance_id": int(sid),
            "boss_hp": 0, "enemy_hp_percent": 1.0, "enemy_ai": eai,
            "enemy_ai_para": epara,
            **_spot_hostage_fields(mid, sid),
            # 夜战/敌队行也走同一套归一（5002 有 belong=0/33，客户端
            # UpdateColor 的 0 分支会画成白格；99/100 保留，inferred）。
            "belong": _spot_row_belong(bel),
            "supply_count": 0, "fix_count": 0,
            # if_random 是 SpotAction::UpdateInfo / MissionAction::LoadSpotaction
            # 的读取键（battle_research §4.3）；真源是 5002.random_get
            # （map_spots_extra.json），随机地格靠它触发。
            "if_random": _spot_if_random(mid, sid),
            "ally_instance_ids": [], "squad_instance_ids": [],
            "seed": _battle_seed(),
        })
    return rows


def _spot_act_rows(mid, teams=None, vehicles=None):
    """白天图（specialType==0）的**全点位** spot_act_info。

    客户端白天路径只用 spot_act_info 建 SpotAction（夜战才用 night_spots）：
    `RequestStartMissionHandle` 的 ==0 分支逐行 `new SpotAction(entry)`，之后
    点选/移动读 `spot[0x118]`；缺行的点位 spotAction 为 null，
    `RequestTeamMove..ctor` 直接 NRE（与 docs/M5.5:302-316 夜战根因同源）。
    旧实现只发「我方一行 + 敌队行」，于是 1-1(4 点) 只有 2 行、12-3(67 点)
    只有 6 行 —— 这是 1-1/12-3 卡死的第一嫌疑（CBT-07）。

    teams/vehicles = [(id, spot_id), ...]：把部署的梯队/机甲覆盖到对应点位行。
    同一点位已有一行时直接复用它（team_id/vehicle_with_user_id 互斥时合并）；
    同点位多队（极端情况）再追加一行，避免丢队伍。

    敌队字段只在 STC 5002 的 enemy_team_id 非 0 时填；GF_WEAK_ENEMY=1 把
    **白天路径**的敌方 HP 也压到 2%（测试打赢路径用，正常 1.0）。
    夜战路径仍走 _night_enemy_rows，本函数不改夜战行为。
    """
    rows = []
    by_spot = {}
    weak = os.environ.get("GF_WEAK_ENEMY", "0") == "1"
    hp = 0.02 if weak else 1.0
    for sid, bel, _typ, _route, eteam, _pkg in _map_spots(mid):
        eteam = int(eteam or 0)
        eai, epara = _enemy_team_ai(eteam) if eteam else (0, "")
        row = {
            "spot_id": int(sid), "team_id": 0, "sangvis_team_id": 0,
            "vehicle_with_user_id": 0,
            "enemy_team_id": eteam,
            "enemy_instance_id": int(sid) if eteam else 0,
            "boss_hp": 0,
            "enemy_hp_percent": hp if eteam else 0.0,
            "enemy_ai": eai, "enemy_ai_para": epara,
            **_spot_hostage_fields(mid, sid),
            "belong": _spot_row_belong(bel),
            "supply_count": 0, "fix_count": 0,
            "if_random": _spot_if_random(mid, sid),
            "ally_instance_ids": [], "squad_instance_ids": [],
            "seed": _battle_seed(),
        }
        rows.append(row)
        by_spot[int(sid)] = row
    for tid, sid in teams or []:
        sid = int(sid or 0)
        tid = int(tid or 0)
        if not sid:
            continue
        if not tid:
            # 只有落位点、没有 team_id 的请求行（空编队/友军/机甲位）：
            # 至少保证该点位有 SpotAction，否则客户端点选仍会 NRE。
            if sid not in by_spot:
                row = {"spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
                       "vehicle_with_user_id": 0, "enemy_team_id": 0,
                       "enemy_instance_id": 0, "boss_hp": 0,
                       "enemy_hp_percent": 0.0, "enemy_ai": 0,
                       "enemy_ai_para": "",
                       **_spot_hostage_fields(mid, sid),
                       "belong": 1, "supply_count": 0,
                       "fix_count": 0,
                       "if_random": _spot_if_random(mid, sid),
                       "ally_instance_ids": [],
                       "squad_instance_ids": [], "seed": _battle_seed()}
                rows.append(row)
                by_spot[sid] = row
            continue
        row = by_spot.get(sid)
        if row is None:
            row = {"spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
                   "vehicle_with_user_id": 0, "enemy_team_id": 0,
                   "enemy_instance_id": 0, "boss_hp": 0,
                   "enemy_hp_percent": 0.0, "enemy_ai": 0,
                   "enemy_ai_para": "",
                   **_spot_hostage_fields(mid, sid),
                   "belong": 1, "supply_count": 0,
                   "fix_count": 0,
                   "if_random": _spot_if_random(mid, sid),
                   "ally_instance_ids": [],
                   "squad_instance_ids": [], "seed": _battle_seed()}
            rows.append(row)
            by_spot[sid] = row
        if int(row.get("team_id") or 0):
            row = dict(row)
            row.update({"team_id": 0, "vehicle_with_user_id": 0})
            rows.append(row)
        row["team_id"] = tid
        # 我方梯队所在格必须画成友好色（旧实现也是恒 1）；否则拿 STC 5002 的
        # 初始 belong 会在部署/占领后被画成红/黄。
        row["belong"] = 1
    for vid, sid in vehicles or []:
        sid = int(sid or 0)
        vid = int(vid or 0)
        if not sid or not vid:
            continue
        row = by_spot.get(sid)
        if row is None:
            row = {"spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
                   "vehicle_with_user_id": 0, "enemy_team_id": 0,
                   "enemy_instance_id": 0, "boss_hp": 0,
                   "enemy_hp_percent": 0.0, "enemy_ai": 0,
                   "enemy_ai_para": "",
                   **_spot_hostage_fields(mid, sid),
                   "belong": 1, "supply_count": 0,
                   "fix_count": 0,
                   "if_random": _spot_if_random(mid, sid),
                   "ally_instance_ids": [],
                   "squad_instance_ids": [], "seed": _battle_seed()}
            rows.append(row)
            by_spot[sid] = row
        row["vehicle_with_user_id"] = vid
        row["belong"] = 1
    return rows


def _fill_missing_spot_rows(rows, mid):
    """给 rows 补齐本图其余点位的最小行（夜战路径用）。

    夜战分支原来只发「我方 + 敌队」行（mission 151 = 21 行），计划模式/
    `_battle_spot_act` 仍按行查点位；补齐到全图 24 行不改变 night_spots
    的 SpotAction 来源，也不重复敌队（敌队已由 _enemy_spot_rows 覆盖）。
    """
    seen = {int(r.get("spot_id") or 0) for r in rows}
    for sid, bel, _typ, _route, _enemy, _pkg in _map_spots(mid):
        sid = int(sid)
        if sid in seen:
            continue
        rows.append({
            "spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
            "vehicle_with_user_id": 0, "enemy_team_id": 0,
            "enemy_instance_id": 0, "boss_hp": 0,
            "enemy_hp_percent": 0.0, "enemy_ai": 0,
            "enemy_ai_para": "",
            **_spot_hostage_fields(mid, sid),
            "belong": _spot_row_belong(bel),
            "supply_count": 0,
            "fix_count": 0, "if_random": _spot_if_random(mid, sid),
            "ally_instance_ids": [],
            "squad_instance_ids": [], "seed": _battle_seed(),
        })
        seen.add(sid)
    return rows


def _cleared_enemy_spots(mid):
    """运行时账本里「守军已被清空」的敌点位集合（静态 5002 enemy_team_id 非 0）。

    为什么必须有它：静态 5002 的 enemy_team_id 是**关卡模板**，整场不会变；
    而夜战敌队的来源 `night_enemy` 在**每个敌方回合**都被
    `Mission/startEnemyTurn` 全量重发，客户端
    `DeploymentController::AnalysisNightEnemy(json, true)` 会按它重新
    `CreateTeam`。生成时若只读静态表，已经击破的敌队会在下一个敌回合复活
    并再次交战（2026-11-23 实机：1348 boss 553 在
    `battleFinish if_enemy_die=true` 之后，下一个 startEnemyTurn 又出现一次
    同一 spot 的 battleFinish —— 服务端反复清同一个点、客户端「已消灭」计数
    却涨，1305「歼灭全部」永远不成立）。

    判据与 1305 判胜的 `battle_settle._all_enemy_cleared` 同源：本场
    `_BATTLE["spot_act_info"]` 里该点**存在行**、且这些行的 enemy_team_id
    全为 0 ⇒ 守军已清。账本里没有该点的行（未开战 / 表缺行）⇒ **不算**
    清空，仍按静态下发（fail-open，避免把没建过的敌队当成已消灭而漏发）。

    只按 **spot_id** 判，不按敌队 id：同一敌队模板会同时出现在多个点位上
    （如 551 同时在 1308/1352），按队 id 过滤会连带吞掉另一个点上的活敌。
    """
    if not mid or int(_BATTLE.get("mission_id") or 0) != int(mid):
        # 账本属于另一场战斗（或已清场）：没有本场运行时真值，按静态下发。
        return set()
    ledger = {}
    for row in _BATTLE.get("spot_act_info") or []:
        try:
            sid = int(row.get("spot_id") or 0)
        except (TypeError, ValueError):
            continue
        if not sid:
            continue
        try:
            e = int(row.get("enemy_team_id") or 0)
        except (TypeError, ValueError):
            e = 1          # 脏值按「敌队还在」处理，绝不误判为已清
        ledger.setdefault(sid, []).append(e)
    cleared = set()
    for sid, _bel, _typ, _route, eteam, _pkg in _map_spots(mid):
        sid = int(sid)
        if not int(eteam or 0):
            continue
        rows = ledger.get(sid)
        if rows and not any(rows):
            cleared.add(sid)
    return cleared


def _night_enemy_rows(mid):
    """夜战敌队 → `night_enemy` 数组（specialType==1 时客户端走这条路）。

    `DeploymentController::AnalysisNightEnemy`(0x2091bd0) 遍历 night_enemy，每条读：
    enemy_team_id / from_spot_id / to_spot_id / boss_hp / enemy_hp_percent(Float) /
    enemy_instance_id(Long) / enemy_ai / enemy_ai_para / hp_percent / hostage_id /
    hostage_hp；随后按 from_spot_id 找点位、`spotAction[0x28] = enemyInstanceId`、
    按 `get_Show()` 分「可见/未发现」两支各建一个队（`DeploymentController::CreateTeam`
    0x2089d14）——**这条路的敌队是客户端自己建并摆到点位上**，不依赖
    GameData 的点位字典（白天路径 `CheckStartMissionEnemyData` 需要的那个字典是空的，
    2026-10-04 运行时实证：statics+0x3b8 计数 0 ⇒ 白天路径建不出敌队）。
    """
    rows = []
    # GF_WEAK_ENEMY=1：夜战敌队 HP 压到 2%（B4 打赢路径实机测试开关）。
    # 正常口径 1.0；战斗是客户端本地模拟，服务端唯一能左右胜负的杠杆
    # 就是这条下发给客户端的 hp 系数（敌队构成在客户端 STC 5003/5035）。
    weak = os.environ.get("GF_WEAK_ENEMY", "0") == "1"
    hp = 0.02 if weak else 1.0
    # A2.2：本场战斗激活时从运行时账本枚举存活实例；from=本回合移动前位置、
    # to=移动后位置（不动者 to=from；未移动回合/新局都 from=to=当前位置）。
    # 已击破/旧点 enemy_team_id=0 不进入运行时实例列表，不会复活。
    runtime = _runtime_enemy_instances(mid)
    if runtime is not None:
        moves = _BATTLE.get("enemy_turn_moves") or {}
        if not isinstance(moves, dict):
            moves = {}
        out = []
        for inst in sorted(runtime, key=lambda x: (int(x["iid"]), int(x["spot"]))):
            row = inst["row"] if isinstance(inst["row"], dict) else {}
            iid = int(inst["iid"])
            team = int(inst["team"])
            spot = int(inst["spot"])
            mv = moves.get(str(iid))
            if not isinstance(mv, dict):
                mv = moves.get(iid) if isinstance(moves, dict) else None
            frm, to = spot, spot
            if isinstance(mv, dict):
                try:
                    frm = int(mv.get("from") or spot)
                except (TypeError, ValueError):
                    frm = spot
                try:
                    to = int(mv.get("to") or spot)
                except (TypeError, ValueError):
                    to = spot
            eai, epara = _enemy_ai_for_instance(row, team)
            ehp = _enemy_row_hp_percent(row)
            tf = _spot_hostage_fields(mid, to)
            try:
                hid = int(row.get("hostage_id")
                          if "hostage_id" in row else tf.get("hostage_id"))
            except (TypeError, ValueError):
                hid = 0
            try:
                hhp = int(row.get("hostage_hp")
                          if "hostage_hp" in row else tf.get("hostage_hp"))
            except (TypeError, ValueError):
                hhp = 0
            out.append({
                "enemy_team_id": team,
                "from_spot_id": int(frm),
                "to_spot_id": int(to),
                "boss_hp": int(row.get("boss_hp") or 0),
                "enemy_hp_percent": float(ehp),
                "enemy_instance_id": iid,
                "enemy_ai": int(eai),
                "enemy_ai_para": str(epara),
                "hp_percent": float(ehp),
                "hostage_id": hid,
                "hostage_hp": hhp,
            })
        return out
    # 运行时账本未激活（静态初始化/无战斗态）：保持旧静态 5002 枚举口径。
    # 运行时账本里已击破的点位不再下发：每个敌回合的全量重发是客户端重建
    # 敌队的唯一入口，漏过滤 = 已歼灭的敌队复活（见 _cleared_enemy_spots）。
    cleared = _cleared_enemy_spots(mid)
    if cleared:
        print("[battle] night_enemy skip cleared spots=%s"
              % sorted(cleared), flush=True)
    for sid, _bel, _typ, _route, eteam, _pkg in _map_spots(mid):
        eteam = int(eteam or 0)
        if not eteam:
            continue
        if int(sid) in cleared:
            continue
        eai, epara = _enemy_team_ai(eteam)
        rows.append({
            "enemy_team_id": eteam,
            "from_spot_id": int(sid),
            # 不移动的敌人必须写 to=from，不能写 0：
            # `AnalysisNightEnemy`(0x2091bd0) 在 playEnemyMove=true（startEnemyTurn）
            # 时先 `cmp from,to; b.eq 下一条`（0x209257c）——from==to 直接跳过
            # 移动分支；to=0 则会走「移动敌人」分支，用 0 去查点位字典失败，
            # 打 `[Error]未找到点<from>|0` 并抛 NRE（2026-11-24 14:41:23 实机
            # logcat 实证，每个敌队每条一次）。服务端目前没有夜战敌人巡逻
            # 账本，敌人位置不变，正确编码就是 from==to（通用：任何夜战图）。
            "to_spot_id": int(sid),
            "boss_hp": 0,
            "enemy_hp_percent": hp,
            "enemy_instance_id": int(sid),
            "enemy_ai": eai,
            "enemy_ai_para": epara,
            "hp_percent": hp,
            "hostage_id": _spot_hostage_fields(mid, sid)["hostage_id"],
            "hostage_hp": _spot_hostage_fields(mid, sid)["hostage_hp"],
        })
    return rows


def _enemy_instance_rows(mid):
    """敌队实例行（`enemy_instance_info` / 计划模式）。

    与 `_enemy_spot_rows` 同源（STC 5002 里 enemy_team_id 非 0 的点位），
    但额外给 `id`/`hp_percent` 等别名键——客户端不同版本对
    enemy_instance_info 的键名口径未完全定案，多给键对 LitJson 的 Contains
    读取无害。真正的敌队创建仍以 spot_act_info 行内字段为准
    （CheckStartMissionEnemyData 0x209e7a4）。

    已击破的点位（见 `_cleared_enemy_spots`）不下发行：startEnemyTurn 每个
    敌回合都重发本键，与 night_enemy 必须同源，否则同一个「已消灭」状态在
    两条通道上互相矛盾（一行说敌队在、night_enemy 说没有）。
    """
    # A2.2：本场战斗激活时以运行时账本为准——spot_id=当前位置，
    # enemy_instance_id 保持原实例身份（移动后不按新点重建）。
    runtime = _runtime_enemy_instances(mid)
    if runtime is not None:
        out = []
        bel_map = _battle_belong() or {}
        for inst in sorted(runtime, key=lambda x: (int(x["iid"]), int(x["spot"]))):
            row = inst["row"] if isinstance(inst["row"], dict) else {}
            sid = int(inst["spot"])
            team = int(inst["team"])
            iid = int(inst["iid"])
            eai, epara = _enemy_ai_for_instance(row, team)
            ehp = _enemy_row_hp_percent(row)
            if sid in bel_map:
                b = _spot_row_belong(bel_map.get(sid))
            else:
                b = _spot_row_belong(row.get("belong"))
            out.append({
                "id": iid,
                "enemy_instance_id": iid,
                "spot_id": sid,
                "team_id": 0,
                "enemy_team_id": team,
                "belong": b,
                "boss_hp": int(row.get("boss_hp") or 0),
                "enemy_hp_percent": ehp,
                "hp_percent": ehp,
                "enemy_ai": int(eai),
                "enemy_ai_para": str(epara),
            })
        return out
    rows = []
    cleared = _cleared_enemy_spots(mid)
    for sid, bel, _typ, _route, eteam, _pkg in _map_spots(mid):
        eteam = int(eteam or 0)
        if not eteam:
            continue
        if int(sid) in cleared:
            continue
        eai, epara = _enemy_team_ai(eteam)
        rows.append({
            "id": int(sid),
            "enemy_instance_id": int(sid),
            "spot_id": int(sid),
            "team_id": 0,
            "enemy_team_id": eteam,
            "belong": _spot_row_belong(bel),
            "boss_hp": 0,
            "enemy_hp_percent": 1.0,
            "hp_percent": 1.0,
            "enemy_ai": eai,
            "enemy_ai_para": epara,
        })
    # 夜战 `night_enemy` 的每个**当前点位**必须有对应实例行
    # （AnalysisNightEnemy → ReadEnemyTeamData）。正常两处同源，这里显式补齐，
    # 避免数据源分叉时缺行导致敌队建不出来（battle_research §4.3）。
    # A2.2：新语义下 from_spot_id 是本回合移动前旧点，补行必须用 to_spot_id
    # （当前位置）且保留 night_enemy 的 enemy_instance_id，避免旧点幽灵行。
    seen = {int(r.get("spot_id") or 0) for r in rows}
    bel_map = _battle_belong() if rows else {}
    for nr in _night_enemy_rows(mid):
        sid = int(nr.get("to_spot_id") or nr.get("from_spot_id") or 0)
        if not sid or sid in seen:
            continue
        seen.add(sid)
        iid = int(nr.get("enemy_instance_id") or sid)
        rows.append({
            "id": iid,
            "enemy_instance_id": iid,
            "spot_id": sid,
            "team_id": 0,
            "enemy_team_id": int(nr.get("enemy_team_id") or 0),
            "belong": _spot_row_belong(bel_map.get(sid, 2)),
            "boss_hp": int(nr.get("boss_hp") or 0),
            "enemy_hp_percent": float(nr.get("enemy_hp_percent") or 1.0),
            "hp_percent": float(nr.get("hp_percent") or 1.0),
            "enemy_ai": int(nr.get("enemy_ai") or 0),
            "enemy_ai_para": str(nr.get("enemy_ai_para") or ""),
        })
    return rows


def _enemy_instance_map(mid):
    """`enemy_instance_info` 的响应形态：{实例id: 行} 字典（不是数组）。

    2026-10-19 实机 crashlog：`MissionAction.ReadEnemyTeamData` 里对入参调
    `JsonData.Keys` → `EnsureDictionary`，服务端此前回 [] 直接抛
    `InvalidOperationException: Instance of JsonData is not a dictionary`
    （DeploymentController.RequestStartMissionHandle，mission 122 复现）。
    因此这里按实例 id 建字典；行内容与 `_enemy_instance_rows` 完全一致。
    """
    out = {}
    for row in _enemy_instance_rows(mid):
        iid = int(row.get("enemy_instance_id") or row.get("id") or 0)
        if iid:
            out[str(iid)] = row
    return out


# ---------------------------------------------------------------- 友军（mission_ally_spots）
# 5061 StcAlly_team 列序（_table_meta.json 5061.columns）：
#   0 id / 4 guns / 6 enemy_team_id / 8 ai / 9 ai_content / 39 vehicle
# ai 形如 "103;20110:10,10,60,180;103"（friend;other;enemy 三段是假设，
# 未在客户端逐字段确认——见 unresolved）。ai_content 形如 "0;0;0"。
_ALLY_CFG_AI_COL = 8
_ALLY_CFG_AI_CONTENT_COL = 9


def _ally_team_cfg(team_id):
    """ally_team_id → 5061 行（dict）；查不到回 None。"""
    for r in _stc_objs("5061"):
        try:
            if str(r[0]) == str(int(team_id or 0)):
                return {
                    "id": int(r[0]),
                    "guns": str(r[4] or ""),
                    "enemy_team_id": int(r[6] or 0),
                    # 5061.initial_type：AllyTeam::SetHp(0x32f2004) 在
                    # 0x32f20e8 get_Int 后写入 AllyTeam+0x48 的 ally_type。
                    "initial_type": int(r[7] or 0) if len(r) > 7 else 0,
                    # 5061.duration（col 23）：SetHp 在 0x32f2138 写入
                    # AllyTeam+0x38 的 duration_end_turn（0x32f2134 get_Int）。
                    "duration": int(r[23] or 0) if len(r) > 23 else 0,
                    "ai": str(r[_ALLY_CFG_AI_COL] or ""),
                    "ai_content": str(r[_ALLY_CFG_AI_CONTENT_COL] or ""),
                    "vehicle": int(r[38] or 0) if len(r) > 38 else 0,
                }
        except (IndexError, TypeError, ValueError):
            continue
    return None


def _static_ally_spots(mid, requested=()):
    """5002.ally_team_id：官方表里写死在该点位的友军，请求没带时补上。

    2026-10-27/10-29 实机：活动图 520526 的 spot 3205358、11925 的 spot
    88600 在 5002 里有 ally_team_id（7207 / 760900）。客户端部署时会按
    本地 5002 在这些点位建 AllyTeam；服务端只信请求里的 ally_spots，请求
    不带时 spot_act_info 没有 ally_instance_ids、ally_instance_info 也没有
    对应实例 → 客户端 `创建TeamSpotId...teamId0TypeallyTeam` /
    `关卡动态数据未找到AllyTeam` → DeploymentController.CreateTeam NRE
    （crashlog 2026-10-29 22:39:13，mission 520526）。
    这里从 5002 额外列（server/data/map_spots_extra.json 的 ally_team_id）
    补齐请求里没有的静态友军；客户端已显式上报的 spot 不重复补。
    """
    try:
        rows = _map_spot_extras(mid)
    except Exception:  # noqa: BLE001 —— 缺表不能让出击挂掉
        return []
    have = set()
    for a in requested or []:
        if isinstance(a, dict):
            try:
                have.add(int(a.get("spot_id") or 0))
            except (TypeError, ValueError):
                continue
    out = []
    for sid, row in (rows or {}).items():
        try:
            atid = int((row or {}).get("ally_team_id") or 0)
            sid_i = int(sid)
        except (TypeError, ValueError):
            continue
        if not atid or not sid_i or sid_i in have:
            continue
        out.append({"spot_id": sid_i, "ally_team_id": atid})
    return out


# support_available 的 1/2/3 语义（数量上限）来自数据分布推断，客户端
# FrashFriendTeamLabel 的对象身份/比较代码尚未反编译确认（契约 §8.2
# 明确写 1/2/3 = 数量上限是 unconfirmed；已确认的只有 0 = 置灰）。
# 默认**只执行 0 = 禁用**，>0 不硬截断，避免误拒 support_available=1
# 的 1351 关的第 2/3 支支援队。设 GF_SUPPORT_LIMIT_STRICT=1 可开启
# 「1/2/3 当硬上限」的对照模式，便于实机验证。
SUPPORT_LIMIT_STRICT = os.environ.get("GF_SUPPORT_LIMIT_STRICT", "0") == "1"


def _mission_support_available(mid):
    """5016.support_available（列名见 data/stc/_table_meta.json）。

    数据调查结论（docs/_round17_support_missions.md）：取值域 {0,1,2,3}；
    0 = 该关不开放支援梯队（客户端置灰，间接证据）；1/2/3 的“可派支援队
    数量上限”语义未证实（契约 §8.2）。查不到任务行时按 0（不开放）处理，
    避免给未知地图凭空放支援。
    """
    row = _mission_row(mid) or {}
    try:
        return int(row.get("support_available") or 0)
    except (TypeError, ValueError):
        return 0


def _static_ally_team_ids(mid):
    """本图 5002 静态友军的 ally_team_id 集合（map_spots_extra.json）。

    mission 0 的 92007/92011-92014 等静态友军 id 不在 5061 里；旧实现只按
    “能否在 5061 查到”二分，会把它们误判成好友支援队，在
    support_available=0 的图上丢掉落位并回 support_disabled（随后又被
    _static_ally_spots 补回，形成“有友军但响应报失败”）。
    """
    ids = set()
    try:
        rows = _map_spot_extras(mid)
    except Exception:  # noqa: BLE001 —— 缺表不能把友军判成支援队
        return ids
    for row in (rows or {}).values():
        atid = _fi_int((row or {}).get("ally_team_id"), 0)
        if atid:
            ids.add(atid)
    return ids


def _is_support_ally_id(atid, mid=0):
    """ally_team_id 是否应归入“好友支援队”通道。

    判定顺序（评审修复）：
      1. **先认 friends.json 的好友 uid** —— 好友支援队优先；
      2. 本图 5002 静态友军（map_spots_extra.ally_team_id）→ 预设友军，
         即使该 id 不在 5061 里（mission 0 的 92007 段）；
      3. 5061 预设友军 → 预设友军；
      4. 其余 id → 支援队（真实好友支援 id 形态尚未抓包，保留宽松兜底）。

    mid 缺省 0：mission 0 本身就有 92007/92011-92014 等不在 5061 的静态
    友军，按本图静态表判定；生产调用方（_split_support_spots /
    _apply_ally_set）都会显式传当前图 id。
    """
    atid = _fi_int(atid, 0)
    if not atid:
        return False
    if _friend_by_uid(atid) is not None:
        return True
    if atid in _static_ally_team_ids(mid):
        return False
    return _ally_team_cfg(atid) is None


def _split_support_spots(mid, spots, limit):
    """把请求里的支援队落位和预设友军分开，并按 support_available 限流。

    判定口径见 `_is_support_ally_id(atid, mid)`：好友 uid / 非本图静态、
    非 5061 的 id = 支援队；本图 5002 静态友军与 5061 预设友军不受限。
    支援上限 <=0 时整段忽略支援落位；>0 时按**不同 ally_team_id** 计数。
    SUPPORT_LIMIT_STRICT=1 时最多放 limit 支；默认（0）只拦 0、不截断
    （1/2/3 的数量语义未证实，见上方常量注释）。
    返回 (保留行, 丢弃行, 实际保留的支援 team id 集合)。
    """
    kept, dropped, support_ids = [], [], set()
    effective = limit if SUPPORT_LIMIT_STRICT else (
        0 if limit <= 0 else 10 ** 6)
    for a in spots or []:
        if not isinstance(a, dict):
            continue
        atid = _fi_int(a.get("ally_team_id"), 0)
        sid = _fi_int(a.get("spot_id"), 0)
        if not atid or not sid:
            continue
        if not _is_support_ally_id(atid, mid):
            kept.append(a)                     # 本图静态 / 5061 预设友军
            continue
        if limit <= 0:
            dropped.append(a)
            continue
        if atid not in support_ids and len(support_ids) >= effective:
            dropped.append(a)
            continue
        support_ids.add(atid)
        kept.append(a)
    if dropped:
        print("[friend] startMission mid=%s support_available=%s 忽略 %d 条"
              "超限支援落位" % (mid, limit, len(dropped)), flush=True)
    return kept, dropped, support_ids


def _build_ally_state(raw_spots):
    """请求里的 mission_ally_spots / ally_spots → (持久化行, ally_instance_info 行)。

    ally_instance_id 取 spot_id（本图唯一、非 0，与 enemy_instance_id 同口径）。
    两键合并后按 (spot_id, ally_team_id) 去重（同一友军可能两处都上报）。
    """
    allies, instances = [], []
    seen = set()
    for a in raw_spots or []:
        if not isinstance(a, dict):
            continue
        sid = int(a.get("spot_id") or 0)
        atid = int(a.get("ally_team_id") or 0)
        if not sid or not atid or (sid, atid) in seen:
            continue
        seen.add((sid, atid))
        iid = sid
        allies.append({
            "ally_instance_id": iid,
            "ally_team_id": atid,
            "spot_id": sid,
            "hp_percent": 1.0,
            "mission_myside_data": a.get("mission_myside_data") or {},
        })
        instances.append({
            "ally_instance_id": iid,
            "ally_team_id": atid,
            "spot_id": sid,
            "hp_percent": 1.0,
        })
    return allies, instances


def _ally_instance_rows():
    """`ally_instance_info` 的响应形态：{实例id: 行} 字典（不是数组）。

    `MissionAction::ReadAllyTeamData`(0x2962370) 先对 `ally_instance_info`
    调 `JsonData.get_Keys`（0x29624e4 → 0x5c2c288）再逐 key 解析：
    与 `enemy_instance_info` 同一个死法 —— 给数组会抛
    `InvalidOperationException: Instance of JsonData is not a dictionary`
    （`ReadEnemyTeamData` 已由 `_enemy_instance_map` 修过，2026-10-19 实机
    12-2 startMission 崩溃实证）。key 必须能 `Int64.Parse`（0x2962560），
    所以用实例 id 的十进制字符串。

    每个 value 交给 `AllyTeam::.ctor(JsonData)`(0x32f1ba8) 和
    `AllyTeam::SetHp`(0x32f2004)。这两处**无 Contains 保护**的键：
      · ally_team_id / ally_instance_id / battleskill_switch（ctor）
      · target_type / ally_type / duration_end_turn / ai / ai_para /
        ally_enemy（SetHp 及其子函数）
    类型：前三项之外，ally_team_id/target_type/ally_type/duration_end_turn/
    ally_enemy 走 get_Int，ai/ai_para 走 get_String，battleskill_switch 走
    get_Bool，ally_instance_id 走 get_Int64。
    `ally_boss_hp` / `ally_enemy_hp_percent` 有 Contains 守卫，但仍按
    get_Int / get_Float(0x5c2bba8) 下发合法值。
    """
    out = {}
    for x in _BATTLE.get("ally_instances") or []:
        iid = int(x.get("ally_instance_id") or x.get("spot_id") or 0)
        if not iid:
            continue
        atid = int(x.get("ally_team_id") or 0)
        cfg = _ally_team_cfg(atid) or {}
        out[str(iid)] = {
            "ally_instance_id": iid,
            "ally_team_id": atid,
            "spot_id": int(x.get("spot_id") or 0),
            "hp_percent": float(x.get("hp_percent") or 1.0),
            "target_type": 0,
            "ally_type": int(cfg.get("initial_type") or 0),
            "duration_end_turn": int(cfg.get("duration") or 0),
            "ai": str(cfg.get("ai") or ""),
            "ai_para": str(cfg.get("ai_content") or ""),
            "ally_enemy": int(cfg.get("enemy_team_id") or 0),
            "ally_boss_hp": 0,
            "ally_enemy_hp_percent": 1.0,
            "battleskill_switch": False,
        }
    return out


def _attach_ally_spot_rows(rows, mid=None):
    """把 ally_instance_ids 写进对应点位行；缺行时补一行最小 SpotAction。

    docs:530-538 的 InitTeamSpots 依赖 ally_instance_ids / get_allyTeams 列表；
    缺行会让友军没有 SpotAction 可挂。
    mid 必须由调用方显式给：mission_start 里本函数跑在
    `_BATTLE["mission_id"] = mid` 之前，缺省取 _BATTLE 会拿到上一场的地图 id
    （表外点位的 if_random 就会按错图算）。
    """
    if not rows:
        return rows
    if mid is None:
        mid = _BATTLE.get("mission_id")
    by_spot = {int(r.get("spot_id") or 0): r for r in rows}
    for a in _BATTLE.get("mission_ally_spots") or []:
        sid = int(a.get("spot_id") or 0)
        iid = int(a.get("ally_instance_id") or sid)
        if not sid:
            continue
        row = by_spot.get(sid)
        if row is None:
            row = {"spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
                   "vehicle_with_user_id": 0, "enemy_team_id": 0,
                   "enemy_instance_id": 0, "boss_hp": 0,
                   "enemy_hp_percent": 0.0, "enemy_ai": 0,
                   "enemy_ai_para": "",
                   **_spot_hostage_fields(mid, sid),
                   "belong": 1, "supply_count": 0,
                   "fix_count": 0,
                   "if_random": _spot_if_random(mid, sid),
                   "ally_instance_ids": [],
                   "squad_instance_ids": [], "seed": _battle_seed()}
            rows.append(row)
            by_spot[sid] = row
        ids = list(row.get("ally_instance_ids") or [])
        if iid not in ids:
            ids.append(iid)
        row["ally_instance_ids"] = ids
        row["belong"] = 1
    return rows


def _attach_squad_sangvis_rows(rows, sangvis_spots, squad_spots, mid=None):
    """把 sangvis_spots / squad_spots 落成点位行（2026-10-23 补）。

    mission_start 以前只解析 spots / vehicle_spots，请求里的
    `sangvis_spots`、`squad_spots` 被整段丢掉 ⇒ 铁血队/机甲小队在
    spot_act_info 里没有行，`_spot_has_friendly_units` 看不到己方单位，
    计划模式点该队也没有 SpotAction 可挂。两类行的字段沿用
    SpotAction::UpdateInfo 的名字：sangvis_team_id / squad_instance_ids。
    """
    if not rows:
        return rows
    if mid is None:
        mid = _BATTLE.get("mission_id")
    by_spot = {int(r.get("spot_id") or 0): r for r in rows}

    def row_for(sid):
        row = by_spot.get(sid)
        if row is None:
            row = {"spot_id": sid, "team_id": 0, "sangvis_team_id": 0,
                   "vehicle_with_user_id": 0, "enemy_team_id": 0,
                   "enemy_instance_id": 0, "boss_hp": 0,
                   "enemy_hp_percent": 0.0, "enemy_ai": 0,
                   "enemy_ai_para": "",
                   **_spot_hostage_fields(mid, sid),
                   "belong": 1, "supply_count": 0,
                   "fix_count": 0, "if_random": _spot_if_random(mid, sid),
                   "ally_instance_ids": [], "squad_instance_ids": [],
                   "seed": _battle_seed()}
            rows.append(row)
            by_spot[sid] = row
        return row

    for sp in sangvis_spots or []:
        if not isinstance(sp, dict):
            continue
        sid = int(sp.get("spot_id") or 0)
        stid = int(sp.get("sangvis_team_id") or sp.get("team_id") or 0)
        if not sid:
            continue
        row = row_for(sid)
        if stid:
            row["sangvis_team_id"] = stid
        row["belong"] = 1
    for sp in squad_spots or []:
        if not isinstance(sp, dict):
            continue
        sid = int(sp.get("spot_id") or 0)
        iid = int(sp.get("squad_instance_id") or sp.get("squad_team_id")
                  or sp.get("id") or 0)
        if not sid:
            continue
        row = row_for(sid)
        ids = list(row.get("squad_instance_ids") or [])
        if iid and iid not in ids:
            ids.append(iid)
        row["squad_instance_ids"] = ids
        row["belong"] = 1
    return rows


# ---------------------------------------------------------------- 机场刷敌（summon_enemy1）
# 数据口径（均为推断，见 unresolved）：
#   5030 StcSpot_buff_config: col5=no_airborne / col6=grow_enemy_pool
#   5031 StcSpecial_spot_config: col33=spot_buff_config_id（值域 0..8 与 5030 对齐）
# 5002 没有显式列引用 5031；这里把 spot_effect 的逗号列表与 special_eft 都当
# 候选 id 去查 5031，只有 buff 命中 5030.grow_enemy_pool>0 才算出兵点。
# 默认 GF_SUMMON_ENEMY=0：151/117/131 等实测无出兵点配置，不应产生刷敌。
_SUMMON_ENABLED = os.environ.get("GF_SUMMON_ENEMY", "0") == "1"
_SPECIAL_SPOT_CACHE = None


def _special_spot_configs():
    global _SPECIAL_SPOT_CACHE
    if _SPECIAL_SPOT_CACHE is None:
        out = {}
        for r in _stc_objs("5031"):
            try:
                out[int(r[0])] = int(r[33] or 0)
            except (IndexError, TypeError, ValueError):
                continue
        _SPECIAL_SPOT_CACHE = out
    return _SPECIAL_SPOT_CACHE


def _spot_buff_configs():
    """5030 行 → {id: {vision_buff, no_airborne, grow_enemy_pool, no_entry}}。"""
    out = {}
    for r in _stc_objs("5030"):
        try:
            out[int(r[0])] = {
                "vision_buff": str(r[4] or ""),
                "no_airborne": int(r[5] or 0),
                "grow_enemy_pool": int(r[6] or 0),
                "no_entry": int(r[7] or 0),
            }
        except (IndexError, TypeError, ValueError):
            continue
    return out


def _grow_spots(mid):
    """本图的出兵点（5030.grow_enemy_pool>0 且 5002 点位引用到对应 5031 行）。"""
    specials = _special_spot_configs()
    buffs = _spot_buff_configs()
    grow_buffs = {bid for bid, b in buffs.items() if b["grow_enemy_pool"] > 0}
    if not grow_buffs:
        return []
    extras = _map_spot_extras(mid)
    out = []
    for sid, _bel, _typ, _route, eteam, _pkg in _map_spots(mid):
        eteam = int(eteam or 0)
        if not eteam:
            continue
        extra = extras.get(str(sid)) or {}
        cands = _route_ids(extra.get("spot_effect"))
        try:
            se = int(extra.get("special_eft") or 0)
            if se:
                cands.append(se)
        except (TypeError, ValueError):
            pass
        for cid in cands:
            bid = specials.get(int(cid))
            if bid in grow_buffs:
                out.append({"spot_id": int(sid), "enemy_team_id": eteam,
                            "spot_buff_config_id": bid})
                break
    return out


def _summon_enemy_rows(mid):
    """`summon_enemy1`：出兵点 → 刷敌行。默认关闭（GF_SUMMON_ENEMY=1 开）。

    条目形状由客户端解析器定案：
    `MissionAction::AnalysicsMissionGrowEnemy`(0x297a124) → `0x297aabc`
    把 summon_enemy1 当**扁平数组**，逐项直接 get_Item：
    spot_id / enemy_team_id / boss_hp / enemy_hp_percent / enemy_ai /
    enemy_ai_para / enemy_instance_id。**没有** grow_enemy 子数组。
    """
    if not _SUMMON_ENABLED:
        return []
    rows = []
    for g in _grow_spots(mid):
        eteam = int(g.get("enemy_team_id") or 0)
        sid = int(g.get("spot_id") or 0)
        if not eteam or not sid:
            continue
        eai, epara = _enemy_team_ai(eteam)
        rows.append({
            "spot_id": sid,
            "enemy_team_id": eteam,
            "boss_hp": 0,
            "enemy_hp_percent": 1.0,
            "enemy_ai": eai,
            "enemy_ai_para": epara,
            "enemy_instance_id": sid,
        })
    return rows


def _night_spots(mid, spot_id=0):
    """night_spots 全图条目（夜战客户端建 SpotAction 的唯一来源）。

    RequestStartMissionHandle(0x209b32c)：specialType==1 走 night_spots 分支，
    逐条 new SpotAction(entry) 并回填 spot[0x118]/spotAction[0xd0]；==0 才走
    spot_act_info。2026-10-20 逐键复核（dis_one/keyscan + 运行时页 dump）：
      · `AnalysisNightSpots`(0x20c85c0) 只读两个键：
        - `spot_id` → `JsonData.get_Int`(0x20c885c)（必须是数字）
        - `belong`  → `JsonData.op_Explicit(string)`(0x20c88a0)
          → `Convert.ToInt32`。**必须是字符串**；给 int 抛
          `InvalidCastException: Instance of JsonData doesn't hold a string`
          （2026-10-19 19:44:30 实机 crashlog 11766-11792 实证）。
      · startMission 的 night_spots 分支（0x209ba34-0x209bbd0）只读
        `spot_id`(0x209baa4 get_Int) / `seed`(0x209bb74 get_Int) /
        `belong`(0x209bbc8 ToEnum→get_Int，字符串可读)。
      · `seed` / `special_eft` / `spot_effect` / `map_code` / `code` 在上述
        两个方法里**都没有读取点**，因此不参与本次 InvalidCast；保留 5002
        原值只为 nightView / listSpecialAction 等 Lua 侧使用。
    缺哪个点位，那个点位的 spot[0x118] 就是 null → RequestTeamMove..ctor NRE。
    白天图客户端忽略这个键；缺表时退回「只给队伍那一个点位」。
    """
    night = []
    if not (spot_id or _mission_special_type(mid) == 1):
        return night
    spots = _map_spots(mid)
    if not spots:
        if spot_id:
            # belong 同样必须是字符串（AnalysisNightSpots 走
            # op_Explicit(string) → Convert::ToInt32；给 int 会抛
            # InvalidCastException，2026-10-19 19:44:30 实机 crashlog）。
            night.append({"spot_id": int(spot_id), "seed": _battle_seed(),
                          "belong": "1"})
        return night
    extras = _map_spot_extras(mid)
    # 归属取**运行时真值**（`_battle_belong()`）：占领（`_settle_spot_capture`）
    # 与合围（`_settle_surround`）都只写这张表；5002 静态列只作本场初值。
    # 旧实现直接下发静态列 ⇒ 任何「全量 night_spots 下发」的端点
    # （startMission 续战 / startEnemyTurn / startOtherSideTurn）都会把已经
    # 占领的点回弹成静态归属，客户端表现为「占领变蓝后又变回中立/红」
    # （2026-11-22 实机：1310 静态 3、endTurn 后变 1，下一次全量下发若读静态
    # 就变回 3）。夜战图客户端**只**有 AnalysisNightSpots 会重画，这条通道
    # 必须与运行时账本同源，否则「服务端数据与客户端显示一致」不成立。
    bel_runtime = _battle_belong()
    if not isinstance(bel_runtime, dict):
        bel_runtime = {}
    for sid, bel, _typ, _route, _enemy, _pkg in spots:
        # 与 spot_act_info 同口径：5002 的 0/33 归一为 3（中性），
        # 99/100 是客户端显式分支、保留（inferred）。夜战图同样会有
        # belong=0 的点位（10068/10143/10645 实测），不归一会画白格。
        # belong 必须是**字符串**：`DeploymentController::AnalysisNightSpots`
        # (0x20c85c0) 对 night_spots 逐条 `elem['belong'].ToString` 走
        # `JsonData.op_Explicit(string)` → `Convert::ToInt32`，给 int 会抛
        # `InvalidCastException: Instance of JsonData doesn't hold a string`
        # （2026-10-19 19:44:30 startEnemyTurn 实机 crashlog 实证）。
        # startMission 的 night_spots 分支用 `elem['belong'].ToEnum<Belong>()`
        # → `JsonData.get_Int()`；get_Int 的 String 分支会
        # `op_Explicit(string)` + `Convert.ToInt32`，字符串同样可读
        # （0x5c2b4e4 跳转表 type=3 实证），因此两处共用字符串形态。
        cur_bel = bel_runtime.get(int(sid), bel)
        row = {"spot_id": int(sid), "seed": _battle_seed(),
               "belong": str(_spot_row_belong(cur_bel)),
               **_spot_hostage_fields(mid, sid)}
        # 5002 的 special_eft / spot_effect 是客户端
        # SpotAction.listSpecialAction / nightView 的数据来源
        # （MissionSkillData.lua 的 get_nightView）。多余键客户端忽略。
        extra = extras.get(str(sid)) or {}
        for k in ("special_eft", "spot_effect", "active_cycle",
                  "forbid_specialspot", "map_code", "code"):
            v = extra.get(k)
            if v not in (None, ""):
                row[k] = v
        night.append(row)
    return night


def _save_battle_state():
    """战斗态落盘（含归属表）。失败只打日志——不该让战斗请求挂掉。"""
    try:
        _BATTLE_STATE_PATH.write_text(
            json.dumps(_BATTLE, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        print("[battle] save state failed: %s" % exc, flush=True)


def _load_battle_state():
    """服务端重启后恢复进行中的战斗（无记录 = 没有进行中的战斗）。"""
    try:
        data = json.loads(_BATTLE_STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except Exception as exc:  # noqa: BLE001
        print("[battle] load state failed: %s" % exc, flush=True)
        return
    if not isinstance(data, dict):
        return
    if data.get("mission_id"):
        _BATTLE.update(data)
        print("[battle] restored state: mission=%s turn=%s ap=%s spots=%d"
              % (data.get("mission_id"), data.get("turn"), data.get("ap"),
                 len(data.get("spot_act_info") or [])), flush=True)
        return
    # 没有进行中的战斗：不恢复 deploy_mission_id（评审修复）。否则
    # Friend/teamGuns 会拿上一局的部署图取预设友军。
    _BATTLE.pop("deploy_mission_id", None)
    # 没有进行中的战斗，但可能留着刚结算的 last_result（实机序列
    # battleFinish → abortMission 之间服务端重启）。必须恢复它，否则
    # abortMission 的空请求体会落到 mid=0 的 lose 分支（胜利判负 /
    # 结算丢失）。last_result 里的 payload 由 abortMission/accountMission
    # 回放前再做一次类型归一（_normalize_mission_payload）。
    last = data.get("last_result")
    if isinstance(last, dict) and last.get("mission_id"):
        _BATTLE["last_result"] = last
        _BATTLE["uid"] = data.get("uid") or ""
        print("[battle] restored last_result: mission=%s kind=%s"
              % (last.get("mission_id"), last.get("kind")), flush=True)


_load_battle_state()


# 续战（重登恢复作战）开关：**默认关闭**。
#
# 2026-10-04 定案（见 docs/M5.5_spotaction_breakthrough.md 续八）：
#   客户端续战落位 = 本地记录回放（PlayerPrefs 键 DeploymentPerform(22971) /
#   PerformEffect(22972) / PlayingPerformMoudle(22974) → DeploymentController::
#   LoadAllAction → PlayMoveRecord → CreateTeam）。写入侧唯一调用链是
#   `DeploymentBackgroundController::OnApplicationQuit`（BL 扫描：全库唯一调用者），
#   而 MonoBehaviour 消息只派发给**退出瞬间仍存活的场景对象**——离开地图时
#   `DeploymentController:OnDestroy()` 已经把组件销毁（实机日志实证），从主界面
#   退出/最近任务清理/强杀都不会落盘（本环境全部实测无写入）。
#   若仍下发 mission_act_info，客户端会显示「作战中」并允许「继续作战」进图，
#   但地图上没有任何梯队（LoadSpotaction/LoadAllAction/CreateTeam 在续战进图时
#   均未执行——方法执行指纹 flagprobe 实证），形成"空图死局"，体验比正常重新
#   部署更差。因此默认不下发：登录即"没有进行中的作战"，玩家重新部署。
#   GF_RESUME=1 打开旧行为（研究用；将来若能触发写侧落盘再启用）。
RESUME_ENABLED = os.environ.get("GF_RESUME", "0") == "1"


def _persist_battle():
    """把战斗态落 L1 `mission_act_info`（**扁平记录**，不是 id->记录 的嵌套字典）。

    真形态（2026-10-03 客户端日志实证，见 docs/M5.5_spotactions 续五）：
    登录时 `LoginController.<CheckAndRequestUpdate>b__82_0(JsonData)` 直接
    `new MissionAction(data['mission_act_info'])` —— **传进去的就是这个键的值本身**，
    ctor 再从它里面读 `mission_id`/`spot_act_info` 等子键。所以：
      - 值必须是 object（写 list 会 `Instance of JsonData is not a dictionary`）；
      - **不能再套一层 mission_id**：套了就变成 `mission_id` 缺失 → ctor 读 0 →
        日志 `missionInfoId0数据未找到！` → NRE → 登录弹「账号数据异常,解析失败」。
      - 数值按 L1 全量口径给字符串（M4 state.py）；`spot_act_info` 这类嵌套结构
        给**真数组/真对象**，不要 json.dumps 成字符串。
    没有进行中的作战时该键为 `null`（真服务端实抓 samples.json 的 Index/index 实证）。

    GF_RESUME=0（默认）时本函数只把记录打到服务端日志、`mission_act_info` 恒 null，
    原因见上方 RESUME_ENABLED 注释。
    """
    mid = _BATTLE.get("mission_id")
    if not mid:
        return
    rec = {
        "mission_id": str(mid),
        "spot_id": str(_BATTLE.get("spot_id") or 0),
        "seed": str(_BATTLE.get("seed") or 0),
        "turn": str(_BATTLE.get("turn") or 1),
        "ap": str(_BATTLE.get("ap") or 0),
        "spot_act_info": _battle_spot_act(),
    }
    # team_instance_info：**装 JSON 的字符串**（与 mission_combination_info 同款）。
    # `ReadTeamGunHp`(0x295f8d0) 对它走 ToString() → Replace("\\","") →
    # JsonMapper.ToObject，而 LitJson 的 JsonData.ToString() 对容器返回
    # "JsonData" ⇒ 直接给对象/数组会抛
    # `Invalid character 'J' in input string`（2026-10-04 实机实证，登录虽被
    # 上层 catch 不弹窗，但 mission_act_info 的解析到此中断）。
    # 解出的结构（运行时 dump 反汇编实证）：{ "<team_id>": { "guns_life":
    # { "<key>": {"id": <枪实例id>, "life": <血量>} } } }——**只回填枪血量**
    # （GF.Battle.Gun::set_life，查不到枪打日志「未找到gun」），不负责队伍落位。
    # guns_life 给空字典 = 默认满血（血量真值本来就在 L1 的 gun 数据里）。
    teams = {}
    for row in _battle_spot_act():
        tid = int(row.get("team_id") or 0)
        if tid:
            teams[str(tid)] = {"guns_life": {}}
    rec["team_instance_info"] = json.dumps(teams, separators=(",", ":"))
    # ally1_add：`ReadAllyDeployData`(0x2960508) 读取（ctor 0x295d544 **无条件**调用，
    # 传的是整个 mission_act_info）——**续战队伍落位的数据源**。值同样是
    # 「装 JSON 的字符串」（bool 参数=1 时 get_String→Replace→ToObject）：
    #   {"<team_id>": <spot_id>}   键 int.Parse、值 get_Int → 存 MissionAction[0x270]
    # 配套的 `target_moved_step`（LoadMoveStepData 0x295ee70，ctor 0x295d3fc 同样
    # 无条件调用）是移动轨迹回放，键同 int、值待解——先不发，落位先靠 ally1_add。
    dep = {}
    for row in _battle_spot_act():
        tid = int(row.get("team_id") or 0)
        sid = int(row.get("spot_id") or 0)
        if tid and sid:
            dep[str(tid)] = sid
    if dep:
        rec["ally1_add"] = json.dumps(dep, separators=(",", ":"))

    # target_moved_step：LoadMoveStepData(0x295ee70) 在 ctor 0x295d3fc 里
    # **bool=1（get_String）** 读取 ⇒ 值必须是「装 JSON 的字符串」。
    # confirmed 形状（运行时 _seg_5 反汇编，skillmap §7.1）：
    #   {"<to_spot_id>": {"<move_type>": {"<id>": 1}}}
    #   外层键 = 目标 spot_id；type 只保存 2/3/4/5/6/9/302/304，
    #   1/7/8 及其它全部跳过；最内层 id → hasMoveStep(1)。
    # 最内层 id 用 move_log.team_id（inferred：MoveStepData.id 未逐字段证实）。
    # RESUME_ENABLED 仍默认 0（续战落位闸门不可达，见上）。
    _RESUME_MOVE_TYPES = (2, 3, 4, 5, 6, 9, 302, 304)
    moves = {}
    for m in _BATTLE.get("move_log") or []:
        try:
            tid = str(int(m.get("team_id") or 0))
            typ = int(m.get("move_type") or 0)
            to = str(int(m.get("to_spot_id") or 0))
        except (TypeError, ValueError):
            continue
        if tid == "0" or to == "0" or typ not in _RESUME_MOVE_TYPES:
            continue
        moves.setdefault(to, {}).setdefault(str(typ), {})[tid] = 1
    if moves:
        rec["target_moved_step"] = json.dumps(moves,
                                              separators=(",", ":"))

    if not RESUME_ENABLED:
        # 只留档到服务端日志，不下发（原因见 RESUME_ENABLED 注释）。
        print("[resume] suppressed mission_act_info: mission=%s turn=%s ap=%s spots=%d rec=%s"
              % (mid, rec["turn"], rec["ap"], len(_battle_spot_act()),
                 json.dumps(rec, ensure_ascii=False, separators=(",", ":"))),
              flush=True)
        rec = None

    def apply(l1):
        l1["mission_act_info"] = rec

    state.mutate(apply, "battle: mission %s turn %s ap %s -> %s"
                 % (mid, _BATTLE.get("turn"), _BATTLE.get("ap"),
                    "record" if rec else "null (GF_RESUME=0)"))
    _save_battle_state()


def _clear_battle_l1(mid):
    def apply(l1):
        l1["mission_act_info"] = None

    state.mutate(apply, "battle: abort mission %s -> null" % mid)


def _clear_stale_resume_on_startup():
    """GF_RESUME=0 时清掉 L1 里残留的 mission_act_info。

    服务端重启后 `_BATTLE` 可能没有进行中的作战（battle_state.json 丢失或
    上一场已结束），但 L1 可能仍留着上一次的 mission_act_info。旧实现只在
    发生战斗事件/battleFinish 时才写 null，于是登录会显示「作战中」却点不进
    （续战关闭时这是空图死局）。启动时若没有恢复中的战斗，直接清成 null。
    """
    if RESUME_ENABLED or int(_BATTLE.get("mission_id") or 0):
        return
    try:
        if state.load().get("mission_act_info") is not None:
            _clear_battle_l1(0)
            print("[resume] startup cleared stale mission_act_info "
                  "(GF_RESUME=0)", flush=True)
    except Exception as exc:  # noqa: BLE001 —— 启动清理失败不该阻塞服务
        print("[resume] startup clear failed: %s" % exc, flush=True)


_clear_stale_resume_on_startup()


# ---------------------------------------------------------------- 妖精/其它战场技能
# 路由：Mission/fairySkillPerform（实抓 mission_bodies.log:15637 /
# requests.log:158618-158620），以及客户端常量表里同族的
# sangvis/vehicle/myforce/arbitrary/building SkillPerform。
#
# 请求体（实抓）：{"fairy_team_id":1,"mission_skill_config_id":1510,
#                  "fairy_spot":97255,"spot_id":[97255]}
# 反汇编 RequestFairySkillStart::SuccessJsonHandleData(0x2b1be08)：
#   **不做业务结算**，而是把响应当 MissionAction 增量交给通用 loader；
#   只有 spot_trans_buiding(0x2b1c048) 与 ap(0x2b1c2b0) 是直接 Contains 读取，
#   其余 loader（teleport/spotTrans/nightEnemy/skill/dieEnemy/allyChange）都是
#   可选键。因此最小合法响应 = {"ap": ...} / {}。
# 技能表 = STC 5046（StcMission_skill），不是 5001：
#   1510 = [illumine, group_id=15, level=10, itemCose=3, startRange=600]。
#   同组 id = group*100 + level（shield 501-510 / reinforce 801-810 /
#   airborne 901-910 / illumine 1501-1510 / heal 2401-2410）。
# 客户端自己扣 FairySupportCommand 与 missionSkill.consumption；服务端**不重复扣**，
# 只做可用性校验与战斗态同步（扣两次会少道具）。
_MISSION_SKILL_CACHE = None
_MISSION_SKILL_SRC = None


def _mission_skill_index():
    """5046 行 → {id: 行}（mtime 变化时重建）。"""
    global _MISSION_SKILL_CACHE, _MISSION_SKILL_SRC
    try:
        src = stc("5046")
    except (OSError, TypeError, ValueError):
        return {}
    if _MISSION_SKILL_CACHE is None or _MISSION_SKILL_SRC is not src:
        out = {}
        for r in (src.get("rows") if isinstance(src, dict) else src) or []:
            try:
                out[int(r[0])] = r
            except (IndexError, TypeError, ValueError):
                continue
        _MISSION_SKILL_CACHE = out
        _MISSION_SKILL_SRC = src
    return _MISSION_SKILL_CACHE or {}


def _mission_skill_row(cfg_id):
    row = _mission_skill_index().get(int(cfg_id or 0))
    if not row:
        return None
    return {
        "id": int(row[0]),
        "code": str(row[2] or ""),
        "group_id": int(row[5] or 0) if len(row) > 5 else 0,
        "level": int(row[6] or 0) if len(row) > 6 else 0,
        "item_cose": int(row[7] or 0) if len(row) > 7 else 0,
        "start_range": int(row[8] or 0) if len(row) > 8 else 0,
    }


def _fairy_skill_cfg_id(ftid, requested):
    """生效的 mission_skill_config_id：请求优先，0 时按 L1 反算。

    5046 对 group_id<100 的 240 行全部满足 id = group_id*100 + level
    （skillmap §10.1，confirmed）。5115.skill_id 的 `*N` 形态里 N 是主技能
    group（如 illumine 妖精 `*15` + skill_lv 10 → 1510，与实抓请求一致）；
    固定数字形态（9001xx）不是 5046 地图技能路径，反算失败就返回 0。
    """
    try:
        cfg = int(requested or 0)
    except (TypeError, ValueError):
        cfg = 0
    if cfg:
        return cfg
    fairy = _fairy_for_team(ftid)
    if not fairy:
        return 0
    info = _fairy_table_row(fairy.get("fairy_id"))
    if not info:
        return 0
    skill = str(info[1] or "").strip()
    if not skill.startswith("*"):
        return 0
    try:
        group = int(skill[1:])
        lv = int(fairy.get("skill_lv") or 1)
    except (TypeError, ValueError):
        return 0
    return group * 100 + max(1, min(10, lv))


def _item_count(item_id):
    for it in state.load().get("item_with_user_info") or []:
        if str(it.get("item_id")) == str(item_id):
            try:
                return int(it.get("number") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _fairy_for_team(team_id):
    """L1 fairy_with_user_info 里 team_id 对应的妖精行（没有回 None）。"""
    for row in (state.load().get("fairy_with_user_info") or {}).values():
        if isinstance(row, dict) and str(row.get("team_id")) == str(team_id):
            return row
    return None


FAIRY_COMMAND_ITEM = 509


def _fairy_skill_response(perform=None):
    """最小合法响应：ap + 当前 spot_act_info + 各 loader 空数组。

    `RequestFairySkillStart::SuccessJsonHandleData`(0x2b1be08) 直接
    Contains 的只有 `ap` / `building_info`；其余 loader
    （`MissionAction::LoadSkillData` 0x296d94c）都有 Contains 守卫，
    空数组 = `IsJsonArrayNull` 直接 return，安全（skillmap §10.2）。

    **删除**：`airborne_2` 与顶层 `next_skill_cd_turn` —— 两者都不被任何
    loader 读取（臆造键）。将来若有官方 CD 样本，`next_skill_cd_turn`
    应放进 `fairy_skill_perform` 条目；条目 4 键的字段顺序/类型仍是
    inferred，未抓到样本，所以默认给空数组，不伪造条目。

    `building_info` 是 SuccessJsonHandleData 直接 Contains 的键：补当前任务
    的合法建筑实例（与 Mission/startMission 同源），不再回缺失键。
    """
    mid = int(_BATTLE.get("mission_id") or _BATTLE.get("deploy_mission_id") or 0)
    buildings = _mission_buildings(mid) if mid else {}
    return {
        "ap": _BATTLE.get("ap") or 0,
        "building_info": buildings,
        # 与 Mission/startMission 同口径：spot_trans_buiding 走
        # ReadBuildingAction(..., bool=1) 的 JsonMapper.ToObject(value.ToString())，
        # 必须是 JSON 字符串；传对象会得到 "JsonData" → Invalid character 'J'。
        "spot_trans_buiding": json.dumps(buildings, ensure_ascii=False),
        "spot_act_info": _battle_spot_act(),
        "fairy_skill_perform": list(perform or []),
        "fairy_skill_on_spot": [],
        "fairy_skill_on_team": [],
        "fairy_skill_on_enemy": [],
        "fairy_skill_on_squad": [],
        "fairy_skill_on_ally": [],
        "fairy_skill_on_sangvis": [],
        "fairy_skill_on_vehicle": [],
        "fairy_skill_on_friend_team": [],
        "fairy_skill_on_friend_sangvis": [],
    }


def _ensure_spot_row(rows, by_spot, spot_id):
    """取/补一个最小 SpotAction 行（空降落点用；if_random 取 5002 真值）。"""
    spot_id = int(spot_id)
    row = by_spot.get(spot_id)
    if row is None:
        row = {"spot_id": spot_id, "team_id": 0, "sangvis_team_id": 0,
               "vehicle_with_user_id": 0, "enemy_team_id": 0,
               "enemy_instance_id": 0, "boss_hp": 0,
               "enemy_hp_percent": 0.0, "enemy_ai": 0,
               "enemy_ai_para": "",
               **_spot_hostage_fields(_BATTLE.get("mission_id") or 0,
                                     spot_id),
               "belong": 1, "supply_count": 0,
               "fix_count": 0,
               "if_random": _spot_if_random(_BATTLE.get("mission_id"),
                                            spot_id),
               "ally_instance_ids": [],
               "squad_instance_ids": [], "seed": _battle_seed()}
        rows.append(row)
        by_spot[spot_id] = row
    return row


def _fairy_airborne(fairy_spot, target_spots, ftid=0):
    """空降：把 fairy_spot 上该妖精梯队的全部 person 行搬到目标点。

    校验（skillmap §8.2–8.4）：
      · `_fairy_for_team(ftid)` 必须存在（妖精已编入该梯队）；
      · 源点行必须是 ftid 的 person（team_id/sangvis_team_id/
        vehicle_with_user_id 任一等于 ftid），避免搬错队；
      · 目标点必须在本图 5002 点位表内，且与 fairy_spot 沿 route 可达
        （BFS）。`spot_belong_condition` 位语义未解码，不据此硬拒。
    搬：team_id / sangvis_team_id / vehicle_with_user_id +
    ally_instance_ids / squad_instance_ids；同步 team_spots / spot_id。
    占领延后到 Mission/endTurn 结算（用户口径 2026-11-22：驻守≠占领），
    落点行 belong 保持原值（敌方 2 / 中立 3）。
    """
    mid = int(_BATTLE.get("mission_id") or 0)
    try:
        ftid = int(ftid or 0)
        fairy_spot = int(fairy_spot or 0)
    except (TypeError, ValueError):
        return False
    if not ftid or _fairy_for_team(ftid) is None:
        print("[fairy] airborne rejected: fairy_team_id=%s not in L1" % ftid,
              flush=True)
        return False
    valid = {int(s[0]) for s in _map_spots(mid)}
    routes = _map_spot_routes(mid)
    target = 0
    for sid in target_spots or []:
        try:
            sid = int(sid)
        except (TypeError, ValueError):
            continue
        if not sid or sid == fairy_spot:
            continue
        if valid and sid not in valid:
            print("[fairy] airborne target %s not in map" % sid, flush=True)
            continue
        if routes and not _route_reachable(routes, fairy_spot, sid):
            print("[fairy] airborne target %s unreachable from %s"
                  % (sid, fairy_spot), flush=True)
            continue
        target = sid
        break
    if not target:
        return False
    rows = _BATTLE.get("spot_act_info") or []
    by_spot = {int(r.get("spot_id") or 0): r for r in rows}
    src = by_spot.get(fairy_spot)
    if src is None:
        print("[fairy] airborne rejected: no spot row at %s" % fairy_spot,
              flush=True)
        return False
    person_fields = ("team_id", "sangvis_team_id", "vehicle_with_user_id")
    if not any(int(src.get(f) or 0) == ftid for f in person_fields):
        print("[fairy] airborne rejected: fairy team %s not at spot %s"
              % (ftid, fairy_spot), flush=True)
        return False
    # 先存目标点原归属（用户口径 2026-11-22：驻守≠占领，空降不占领）：
    # 优先取已有行的 belong；目标点没有行时退回运行时归属表（5002 belong
    # 列初值，缺省由 _spot_row_belong 归一为 3 中立）。必须先存再落人：
    # _ensure_spot_row 新建行的 belong=1 初值若不恢复，后续 _settle_spot_
    # capture 的 _merge_spot_rows 合并同点两行时会走「任一行是我方就取 1」
    # 规则（_merge_spot_row_into），把真敌行/中立行拉成 1，绕过「占领统一
    # 到 Mission/endTurn 结算」。
    old_row = by_spot.get(target)
    old_belong = _spot_row_belong(old_row.get("belong")) if old_row is not None \
        else _spot_row_belong((_battle_belong() or {}).get(target, 0))
    dst = _ensure_spot_row(rows, by_spot, target)
    moved = False
    for f in person_fields:
        val = int(src.get(f) or 0)
        if not val:
            continue
        if int(dst.get(f) or 0) and int(dst.get(f) or 0) != val:
            # 落点已有别的队伍：不覆盖，保留原队并用新行承接（同一 spot
            # 多行的口径与 _spot_act_rows 一致）。
            dst = dict(dst)
            rows.append(dst)
            by_spot[target] = dst
        dst[f] = val
        src[f] = 0
        if f == "team_id":
            _BATTLE.setdefault("team_spots", {})[str(val)] = target
        moved = True
    for key in ("ally_instance_ids", "squad_instance_ids"):
        ids = [int(x) for x in (src.get(key) or [])]
        if not ids:
            continue
        cur = [int(x) for x in (dst.get(key) or [])]
        for x in ids:
            if x not in cur:
                cur.append(x)
        dst[key] = cur
        src[key] = []
        moved = True
    if not moved:
        return False
    # 空降同样延后到 Mission/endTurn 结算占领（底层逻辑统一：驻守≠占领；
    # 特殊关卡例外以后单独处理）。恢复原归属：新建行 belong=1 的初值不能
    # 留下，否则同点合并时会把目标点拉成己方（见上方 old_belong 注释）。
    dst["belong"] = old_belong
    _BATTLE["spot_id"] = target
    print("[fairy] airborne team=%s %s -> %s" % (ftid, fairy_spot, target),
          flush=True)
    return True


def _fairy_hit_enemy(target_spots, ratio):
    """对目标点敌队做服务端血量记账（客户端本地战斗另算）。"""
    hit = False
    for sid in target_spots or []:
        try:
            sid = int(sid)
        except (TypeError, ValueError):
            continue
        for row in _BATTLE.get("spot_act_info") or []:
            if int(row.get("spot_id") or 0) != sid:
                continue
            if not int(row.get("enemy_team_id") or 0):
                continue
            hp = float(row.get("enemy_hp_percent") or 1.0)
            row["enemy_hp_percent"] = round(max(0.0, hp * ratio), 4)
            if "hp_percent" in row:
                row["hp_percent"] = row["enemy_hp_percent"]
            hit = True
    return hit


def _fairy_reinforce():
    """增援：5016 有 reinforce_ally_team/reinforce_ally_spot 时补一个友军实例。

    当前数据里这两个列在 11482/10820 均为空（实测），所以实际不会触发；
    没有瞎猜 ally_team_id。
    """
    mid = int(_BATTLE.get("mission_id") or 0)
    row = _mission_row(mid) or {}
    atid = _mi_int(row, "reinforce_ally_team")
    spot = _mi_int(row, "reinforce_ally_spot")
    if not atid or not spot:
        return False
    allies = _BATTLE.setdefault("mission_ally_spots", [])
    if any(int(a.get("ally_team_id") or 0) == atid
           and int(a.get("spot_id") or 0) == spot for a in allies):
        return False
    new_row = {"ally_instance_id": spot, "ally_team_id": atid,
               "spot_id": spot, "hp_percent": 1.0,
               "mission_myside_data": {}}
    allies.append(new_row)
    _BATTLE.setdefault("ally_instances", []).append({
        "ally_instance_id": spot, "ally_team_id": atid,
        "spot_id": spot, "hp_percent": 1.0})
    _attach_ally_spot_rows(_BATTLE.get("spot_act_info") or [])
    print("[fairy] reinforce ally_team=%s spot=%s" % (atid, spot), flush=True)
    return True


@handler("Mission/fairySkillPerform")
def mission_fairy_skill_perform(uid, req):
    """战场妖精技能（照明/空降/炮击/增援/治疗…）。

    请求键：fairy_team_id / mission_skill_config_id / fairy_spot / spot_id[]。
    校验：5046 行必须存在；item 509（妖精指令）不足时只记日志、不改账本
    （客户端自己扣，服务端重复扣会少道具——见上方注释）。
    未知 code 返回最小合法结构，**不落未注册兜底**。
    """
    try:
        ftid = int(req.get("fairy_team_id") or 0)
        fairy_spot = int(req.get("fairy_spot") or 0)
    except (TypeError, ValueError):
        ftid, fairy_spot = 0, 0
    # 请求里的 mission_skill_config_id 优先；为 0 时按 5115.skill_id `*N`
    # + L1 skill_lv 反算（skillmap §10.1）。
    cfg_id = _fairy_skill_cfg_id(ftid, req.get("mission_skill_config_id"))
    target_spots = []
    raw_spots = req.get("spot_id")
    if not isinstance(raw_spots, (list, tuple)):
        raw_spots = [raw_spots] if raw_spots not in (None, "") else []
    for x in raw_spots:
        try:
            target_spots.append(int(x))
        except (TypeError, ValueError):
            continue
    cfg = _mission_skill_row(cfg_id)
    if not cfg:
        print("[fairy] unknown mission_skill_config_id=%s (fairy_team=%s)"
              % (cfg_id, ftid), flush=True)
        return _fairy_skill_response()
    have = _item_count(FAIRY_COMMAND_ITEM)
    if cfg["item_cose"] and have < cfg["item_cose"]:
        # 客户端本地已校验/扣减；服务端只提示，不再扣第二次。
        print("[fairy] item %s low: have=%s need=%s skill=%s"
              % (FAIRY_COMMAND_ITEM, have, cfg["item_cose"], cfg["code"]),
              flush=True)
        return _fairy_skill_response()
    fairy = _fairy_for_team(ftid)
    if fairy is None:
        print("[fairy] fairy_team_id=%s not found in L1" % ftid, flush=True)
    code = (cfg["code"] or "").strip()
    if code == "illumine":
        # 夜视点位记录：供后续响应/调试查询；客户端本地做视野渲染。
        seen = _BATTLE.setdefault("night_vision_spots", [])
        for sid in target_spots:
            if sid and sid not in seen:
                seen.append(sid)
    elif code == "airborne":
        _fairy_airborne(fairy_spot, target_spots, ftid)
    elif code in ("Landmines", "position"):
        _fairy_hit_enemy(target_spots, 0.7)
    elif code == "reinforce":
        _fairy_reinforce()
    # air_attack / bombard / trap 在 5046 没有行（skillmap §10.3，
    # 0 行命中），原分支是死代码，已删除；若请求带这些 code，
    # 5046 查不到会先走上面的 unknown 分支。
    # heal/fighting/crit/armor/shield/defense/target/command/rescue/combo 等
    # 由客户端本地结算；服务端无血量/护盾字段可写，保持空效果。
    _BATTLE.setdefault("fairy_cd", {})[str(ftid)] = \
        int(_BATTLE.get("turn") or 1) + 1
    print("[fairy] perform team=%s cfg=%s code=%s spots=%s"
          % (ftid, cfg_id, code, target_spots), flush=True)
    resp = _fairy_skill_response()
    if os.environ.get("GF_FAIRY_LOG_STATE", "0") == "1":
        _persist_battle()
    return resp


@handler("Mission/sangvisSkillPerform")
@handler("Mission/vehicleSkillPerform")
@handler("Mission/myforceSkillPerform")
@handler("Mission/arbitrarySkillPerform")
@handler("Mission/buildingSkillPerform")
def mission_other_skill_perform(uid, req):
    """同族战场技能最小合法响应（客户端常量表里存在这些路由）。

    没有对应的静态表/请求样本前不回未注册兜底：返回 ap + 当前
    spot_act_info，客户端通用 loader 按 Contains 读取，不会 NRE。
    """
    return {"ap": _BATTLE.get("ap") or 0,
            "spot_act_info": _battle_spot_act(),
            "fairy_effect": []}


@handler("Mission/endEnemyTurn")
def mission_end_enemy_turn(uid, req):
    """敌方回合结束（实抓）。RequestEndEnemyTurnHandle(0x20d2e64) 是
    CheckEndlessScore 的消费端之一，积分关在此刷分。

    规格 A2.3：敌方路径点占领的唯一结算点。把所有带敌方守军
    （enemy_team_id != 0）点位 belong 置 2，同步 `_battle_belong()`；只收集
    本次非 2→2 的变化点位。白天图下发 `change_belong`（{点位str: 2}），
    夜战图下发全量 `night_spots`（belong 字符串，同 startTurn/endTurn 口径）。
    不结算合围、不判胜/判负、不挂 mission_win_result。
    """
    mid = int(_BATTLE.get("mission_id") or 0)
    changed = _enemy_capture_settle(mid, "Mission/endEnemyTurn")
    resp = {"spot_act_info": _battle_spot_act(),
            "type5_score": _refresh_type5_score(mid)}
    if _mission_special_type(mid) == 1:
        resp["night_spots"] = _night_spots_state(mid)
    else:
        resp["change_belong"] = {str(int(sid)): 2 for sid in changed}
    # ===== 第 4 轮 T4：endEnemyTurn 不判胜、不挂整关结果（R2/R3）=====
    # 包围结算与判胜统一在 Mission/startTurn；本端点只回回合态与归属。
    return resp
