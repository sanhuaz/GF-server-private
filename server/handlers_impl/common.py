"""handlers.py 公共层原文搬运（源：server/handlers.py 头部常量/注册缓存/压缩包内静态表/邮件/包裹/共用转换与账本；BASE 因本文件深一层目录而多包一层 dirname）。"""
import json
import os
import re
import struct
import sys
import threading
import zipfile
from pathlib import Path

import state

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STC_DIR = os.path.join(BASE, "data", "stc")
L1_FILE = os.path.join(BASE, "content", "player", "l1.json")
PRODUCTS_FILE = os.path.join(BASE, "content", "player", "products.json")
MAIL_FILE = os.path.join(BASE, "content", "player", "mail.json")
# 商城「上限扩充」货架（静态表，实抓自官方响应；客户端 InitConstructionGoodsData
# 会按 max_limit 逐项索引这张表，空表直接 IndexOutOfRange → 商店整屏不建）
MAX_COST_FILE = os.path.join(BASE, "content", "mall", "max_cost_list.json")
# 诊断回放文件（存在即回放官方实抓响应，见 mall_static_tables）
MALL_SAMPLE_FILE = os.path.join(BASE, "data", "_mall_sample_response.json")
# 诊断开关：存在则不做「活动页代币价 → 钻石价」转换（见 _gem_convert）
MALL_KEEP_TOKEN_FILE = os.path.join(BASE, "data", "_mall_keep_token")
# 诊断开关：按 classification 分臂的换算策略（见 _mall_ab_policy）
MALL_AB_FILE = os.path.join(BASE, "data", "_mall_ab.json")
# 活动页钻石化后的落点：礼包 → 特惠礼包（见 _gem_convert）
MALL_GEM_TARGET_CLS = "3001"
# 奖池表（商城商品 prize_id → 奖励，见 prize_rows）
PRIZE_FILE = os.path.join(STC_DIR, "prize_info.json")
# 前线协议赛季配置（表 5187 抽出：发奖地图/皮肤/时间，见 battlepass_rewards）
BP_REWARD_FILE = os.path.join(STC_DIR, "battlepass_reward.json")
# 前线协议钻石解锁价（热加载；解锁标记道具 = 140085，见 battlepass_all_bonus）
BP_PRICE_FILE = os.path.join(BASE, "content", "battlepass.json")
BP_UNLOCK_ITEM = 140085

HANDLERS = {}

_lock = threading.Lock()
_cache = {}  # tag -> (mtime, obj)


def handler(name):
    def deco(fn):
        HANDLERS[name] = fn
        return fn
    return deco


def dispatch(key, uid, req):
    """按 "Ctl/Act" 找 handler；未知端点返回 None。"""
    fn = HANDLERS.get(key)
    if key in {"Gun/teamGun", "Gun/teamGuns", "Gun/exchangeTeam", "Gun/applyShareTeam",
               "Gun/presetToTeam", "Equip/gunEquip", "Gun/combineGun", "Commander/changeGender"}:
        # 编队等接口成功回 []，成就系统的 dict 后置钩子不处理。锁内保留短暂的达成态。
        from .quest import _career_snapshot
        with state._lock:
            gender = state.ui(state.load()).get("gender") if key == "Commander/changeGender" else None
            result = fn(uid, req)
            if result == []:
                event = None
                if key == "Gun/combineGun":
                    event = "combine_gun"
                elif (key == "Commander/changeGender" and str(gender) in ("0", "1")
                      and str(state.ui(state.load()).get("gender")) != str(gender)):
                    event = "change_gender"
                _career_snapshot(event)
            return result
    return fn(uid, req) if fn else None


def l1():
    """玩家数据（mtime 热加载）。"""
    with _lock:
        mtime = os.path.getmtime(L1_FILE)
        rec = _cache.get("l1")
        if not rec or rec[0] != mtime:
            with open(L1_FILE, encoding="utf-8") as f:
                _cache["l1"] = (mtime, json.load(f))
        return _cache["l1"][1]


def stc(name):
    """静态表 data/stc/<name>.json（mtime 热加载）。

    name 只允许小写下划线（全部由代码写死，不来自请求），再拼目录内路径。
    """
    if not re.match(r"^[a-z0-9_]+$", name):
        raise ValueError("bad stc name: %r" % name)
    path = os.path.join(STC_DIR, name + ".json")
    with _lock:
        mtime = os.path.getmtime(path)
        rec = _cache.get("stc:" + name)
        if not rec or rec[0] != mtime:
            with open(path, encoding="utf-8") as f:
                _cache["stc:" + name] = (mtime, json.load(f))
        return _cache["stc:" + name][1]


# ---------------------------------------------------------------- 压缩包内静态表
# 少数表只在 data/cdn/stc_package.zip 里，没有落成 data/stc/<name>.json。
# 这里只读解析（.stc 容器格式与 tools/stc_table_extract.py 相同），带 mtime
# 缓存，**不写盘**；解析失败回 []，调用方自行回退旧逻辑。
STC_PACKAGE_FILE = os.path.join(BASE, "data", "cdn", "stc_package.zip")
_STC_ZIP_COLUMNS = {
    # 5068 Cmd.StcRecommended_formula（19 列，列名由类字段序确认）
    "5068": ("id", "develop_type", "type", "name", "en_name", "content",
             "background", "mp", "ammo", "mre", "part", "type_rarity",
             "preview", "is_produce", "produce_mp", "produce_ammo",
             "produce_mre", "produce_part", "produce_preview"),
    # 5114 Cmd.StcOrganization_bounty（部门悬赏，128 行 / 5 个 int 列）
    #   列序 = typed_inventory.v2.tsv:81476 的字段声明序；quantity = 发放份数
    #   （不是等级经验），organization_level = 该档需要的部门等级。
    "5114": ("id", "org_id", "reward", "quantity", "organization_level"),
    # 5167 Cmd.StcCareer_quest（生涯任务行，16 列）
    #   列名 = typed_inventory.v2.tsv 里 Cmd.StcCareer_quest 的声明序，
    #   与 .stc 头列型串 issssiisssiiissi 逐列一致。
    "5167": ("id", "type", "unlock_lv", "unlock_ids", "unlock_label",
             "count", "prize_id", "title", "content", "unlock_course",
             "new_type", "grade_id", "sort", "condition", "new_unlock_ids",
             "goto_page_id"),
    # 5168 Cmd.StcCareer_quest_group（分组标题，iiissi）
    "5168": ("id", "type", "sub_type", "title", "sub_title",
             "function_control_id"),
    # 5169 Cmd.StcCareer_quest_grade（档位，iiiss）
    #   注意：ask 里写的 parent_id/sort 是 Cmd.StcMall_classification 的同形
    #   列名；本表在 metadata 里的字段名是 group/grade（位序完全相同：
    #   第 2 列 = 分组 2..12，第 3 列 = 档位 11..61）。
    "5169": ("id", "group", "grade", "name", "description"),
    # 5188 Cmd.StcDaily（21 行，19 列）/ 5189 Cmd.StcWeekly（11 行，18 列）：
    #   identity 就是每日/每周任务 id，Index/Quest 的列表字段用它填真实 id。
    "5188": ("identity", "mission_type", "type", "count", "user_exp", "mp",
             "ammo", "mre", "part", "core", "gem", "gun_id", "item_ids",
             "title", "content", "function_control_id", "prize_id",
             "exchange_prize_id", "goto_page_id"),
    "5189": ("identity", "type", "count", "user_exp", "mp", "ammo", "mre",
             "part", "core", "gem", "gun_id", "item_ids", "title", "content",
             "function_control_id", "prize_id", "exchange_prize_id",
             "goto_page_id"),
    # 5204 Cmd.StcReturnEvent（回归活动页配置，5 行）：
    #   page_id 1=签到 / 2=任务 / 3=基金 / 4=占位 / 5=邀请码。
    #   page1.return_task 形如 "1,30,30004;…"（天,活跃度,奖励id）；
    #   page2.return_task 形如 "1:1,2,3;…"（天:任务id列表），prize_id 是
    #   "活跃度,奖励id" 档位表；page3 同形；page5.prize_id 是单个奖励 id。
    #   列名 = typed_inventory 里 Cmd.StcReturnEvent 的字段声明序。
    "5204": ("id", "page_id", "continuous_time", "return_task", "prize_id",
             "prize_id_extra"),
    # 5205 Cmd.StcReturnTask（21 个回归任务定义）：
    #   count=完成需要的次数，prize_id=完成奖励（30011-30031），
    #   activity_bonus=完成时增加的活跃度（20/30）。
    "5205": ("id", "type", "count", "title", "describe",
             "function_control_id", "prize_id", "activity_bonus",
             "goto_page_id"),
}
_STC_TYPE_CHAR = {0x05: "i", 0x08: "i", 0x0B: "s", 0x09: "f", 0x01: "b"}


def _parse_stc_blob(blob):
    """解析 .stc 容器 → [[列值, ...], ...]（与 tools/stc_table_extract.py 同格式）。

    头：[u16 表号][u32 payload][u32 行数][u8 列数][列类型×N]
        [行块目录 (u32 首行ID, u32 块偏移)×M][行数据]。
    列型 05/08=int32、09=float32、01=bool、0B=字符串（[enc u8][len u16][utf8]）。
    坏数据一律回 []，不抛。
    """
    try:
        if len(blob) < 12:
            return []
        _tid, _payload, _nrows, ncols = struct.unpack_from("<HIIB", blob, 0)
        types = list(blob[11:11 + ncols])
        p = 11 + ncols
        if p + 8 > len(blob):
            return []
        _first_rowid, first_off = struct.unpack_from("<II", blob, p)
        ndir = max(0, (first_off - p) // 8)

        def read_val(t, off):
            if t == 0x0B:
                ln = struct.unpack_from("<H", blob, off + 1)[0]
                return (blob[off + 3:off + 3 + ln].decode("utf-8", "replace"),
                        off + 3 + ln)
            if t == 0x01:
                return bool(blob[off]), off + 1
            if t in (0x05, 0x08):
                return struct.unpack_from("<i", blob, off)[0], off + 4
            if t == 0x09:
                return struct.unpack_from("<f", blob, off)[0], off + 4
            raise ValueError("unknown col type %02X" % t)

        rows = []
        for blk in range(ndir):
            _rid, off = struct.unpack_from("<II", blob, p + blk * 8)
            if blk + 1 < ndir:
                end = struct.unpack_from("<I", blob, p + (blk + 1) * 8 + 4)[0]
            else:
                end = len(blob)
            o = off
            if o < 0 or o > len(blob):
                continue
            while o < end:
                vals = []
                for t in types:
                    v, o = read_val(t, o)
                    vals.append(v)
                rows.append(vals)
        return rows
    except (IndexError, struct.error, ValueError):
        return []


def _stc_zip_rows(table_id):
    """只读 data/cdn/stc_package.zip 里的 <table_id>.stc → [dict]（mtime 缓存）。

    table_id 只允许数字；列名取 _STC_ZIP_COLUMNS（未登记的表回原始行）。
    包不存在/条目缺失/解析失败回 []，不写盘、不抛。
    """
    name = str(int(table_id))
    with _lock:
        try:
            mtime = os.path.getmtime(STC_PACKAGE_FILE)
        except OSError:
            return []
        key = "stczip:" + name
        rec = _cache.get(key)
        if rec and rec[0] == mtime:
            return rec[1]
        rows = []
        try:
            with zipfile.ZipFile(STC_PACKAGE_FILE) as zf:
                entry = None
                for n in zf.namelist():
                    if n.rsplit("/", 1)[-1] == name + ".stc":
                        entry = n
                        break
                if entry is not None:
                    rows = _parse_stc_blob(zf.read(entry))
        except (OSError, ValueError, zipfile.BadZipFile):
            rows = []
        cols = _STC_ZIP_COLUMNS.get(name)
        if cols and rows:
            rows = [dict(zip(cols, r)) for r in rows]
        _cache[key] = (mtime, rows)
        return rows


def _env_int(name, default=0):
    """环境变量整数开关（坏值回 default，不让导入期因拼错而崩）。"""
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return int(default)


def ui():
    """L1 user_info 快捷方式。"""
    return l1()["user_info"]


def _career_mail_open(mail, now):
    return (str(mail.get("if_received", 0)) == "0"
            and 0 <= _career_int(mail.get("start_time", 0), -1) <= now
            <= _career_int(mail.get("end_time", 2147483647), -1))


def _client_mails(mails, d=None):
    """主线、七日补给和生涯都按邮件存在性判可领。已领原件只留在存档。"""
    result, seen = [], set()
    for m in mails:
        if not isinstance(m, dict):
            continue
        kind = str(m.get("type"))
        if str(m.get("if_received")) == "1" and (
                kind in ("10", "14") or str(m.get("remark")).startswith("local_main_")):
            continue
        if kind == "21":
            if d is None:
                d = state.load()
            book = d.get("_career_quests", {})
            key = str(m.get("sub_id"))
            now = state.now()
            if (key in book.get("paid", {}) or key not in book.get("done", {})
                    or book.get("mail_id", {}).get(key) != _mi_int(m, "id")
                    or ("21", key) in seen or not _career_mail_open(m, now)):
                continue
            seen.add(("21", key))
        if kind == "14":
            day = _mi_int(m, "sub_id")
            now = state.now()
            if day in seen or not _mi_int(m, "start_time") <= now <= _mi_int(m, "end_time", now):
                continue
            seen.add(day)
        result.append(m)
    return result


def mails_content(*, for_update=False):
    """邮件列表（content/player/mail.json，mtime 热加载）。行 schema 见
    samples 里 Index/home 的 index_getmaillist。文件缺失回空表。"""
    try:
        with _lock:
            try:
                mtime = os.path.getmtime(MAIL_FILE)
            except FileNotFoundError:
                if not for_update:
                    return []
                # 存档契约允许缺失 mail.json。首次发奖时创建可供 _save_mails 写回的列表。
                _cache["mails"] = (None, [])
                return _cache["mails"][1]
            rec = _cache.get("mails")
            if not rec or rec[0] != mtime:
                with open(MAIL_FILE, encoding="utf-8") as f:
                    _cache["mails"] = (mtime, json.load(f))
            return _cache["mails"][1]
    except OSError:
        if for_update:
            raise
        return []


# 邮件写回用固定字面量路径（与 state.py 同口径：不从请求拼路径）。
_MAIL_PATH = Path(__file__).resolve().parent.parent / "content" / "player" / "mail.json"
_MAIL_TMP = Path(__file__).resolve().parent.parent / "content" / "player" / "mail.json.tmp"


def _save_mails():
    """把内存中的邮件表写回 mail.json（原子替换，同 state.save 口径）。"""
    with _lock:
        rec = _cache.get("mails")
        if not rec:
            return
        _MAIL_TMP.write_text(json.dumps(rec[1], ensure_ascii=False),
                             encoding="utf-8")
        _MAIL_TMP.replace(_MAIL_PATH)
        _cache.pop("mails", None)     # 下次 mtime 检查时重载


def _item_num(d, item_id):
    for it in d.get("item_with_user_info") or []:
        if str(it.get("item_id")) == str(item_id):
            return int(it.get("number") or 0)
    return 0


def _game_config_int(name, default=0):
    """game_config_info（服务端表是 [{parameter_name,parameter_type,
    parameter_value,client_require}] 结构，data/stc/game_config_info.json）。"""
    try:
        for r in stc("game_config_info"):
            if str(r.get("parameter_name")) == name:
                return int(r.get("parameter_value") or default)
    except (OSError, TypeError, ValueError):
        pass
    return default


def _bj_day_start(ts):
    """北京时间当天 00:00 的时间戳（游戏日切点）。"""
    return ((int(ts) + 8 * 3600) // 86400) * 86400 - 8 * 3600


_PKG_LIST_KEYS = ("gun_id", "furniture", "equip_ids", "fairy_ids", "chip")
_PKG_STR_KEYS = ("item_ids", "gift", "coins", "skin")
_PKG_KEYS = ("user_exp", "mp", "ammo", "mre", "part", "gem", "core",
             "gun_id", "item_ids", "gift", "furniture", "equip_ids", "coins",
             "skin", "bp_pay", "fairy_ids", "chip")


def _package(**kv):
    """Package 的标准键集（与官方样本 samples.json:82158-82176 的 ex_prize 同形）。"""
    p = {k: ([] if k in _PKG_LIST_KEYS else ("" if k in _PKG_STR_KEYS else 0))
         for k in _PKG_KEYS}
    p.update(kv)
    return p


def _merge_package(dst, src):
    """把 src 的 package 累加进 dst（同键相加/串接）。

    commander_uniform 不在 _PKG_KEYS 里（见 _prize_package 注释），但必须在这里
    显式合并：_chess_row_package 走的就是 `_merge_package(p, _prize_package(...))`，
    不合并就会把制服键丢掉（兑换/抽奖 prize 行 = 0 入账的直接原因之一）。
    """
    for k in _PKG_KEYS:
        v = src.get(k)
        if not v:
            continue
        if k in _PKG_LIST_KEYS:
            dst[k] = list(dst.get(k) or []) + list(v)
        elif k in _PKG_STR_KEYS:
            a, b = str(dst.get(k) or ""), str(v)
            dst[k] = (a + "," + b).strip(",") if a else b
        else:
            dst[k] = int(dst.get(k) or 0) + int(v)
    cu = src.get("commander_uniform")
    if cu:
        dst["commander_uniform"] = list(dst.get("commander_uniform") or []) + list(cu)
    # equips 同样不在 _PKG_KEYS（客户端 GetPackage 读的整行数组口径，
    # 见 _grant_package 的 equip 分支）——合并时不能丢。
    eq = src.get("equips")
    if eq:
        dst["equips"] = list(dst.get("equips") or []) + list(eq)
    return dst


def add_commander_experience(d, amount):
    """把指挥官经验加到官方字段 experience，并按低等级官方阈值同步 lv。

    客户端 GameData::ExpToLevel 用 experience 计算显示等级，不读
    user_info.lv。历史实现把奖励的 user_exp 错写到 user_info.user_exp，
    造成奖励领取后经验没涨、等级闸门（如“指挥官3级后解锁”）一直锁着。
    高等级段改用客户端计算即可，这里不拿近似公式覆盖已高于25的 lv。
    """
    try:
        gain = int(amount or 0)
    except (TypeError, ValueError):
        return 0
    if gain <= 0:
        return 0
    u = state.ui(d)
    total = max(0, int(u.get("experience") or 0)) + gain
    u["experience"] = str(total)
    # lv<=25: 升到下一级需要 100*当前等级经验（累计）。
    lv, used = 1, 0
    while lv < 25 and total >= used + 100 * lv:
        used += 100 * lv
        lv += 1
    if lv <= 25 and total < used + 100 * lv:
        # 只在低等级区间内由本函数负责 lv，高等级账号保持既有服务端值。
        try:
            if int(u.get("lv") or 1) <= 25:
                u["lv"] = str(lv)
        except (TypeError, ValueError):
            u["lv"] = str(lv)
    return gain


def migrate_buggy_commander_experience(d):
    """一次性修正旧版本误写的 user_info.user_exp → experience。

    仅迁移服务端自己曾经写出的伪字段，不触碰任何 achievement/guide 值。
    返回 True 表示发生了迁移（调用方负责保存）。
    """
    u = state.ui(d)
    if "user_exp" not in u:
        return False
    raw = u.pop("user_exp", None)
    try:
        v = int(raw or 0)
    except (TypeError, ValueError):
        v = 0
    if v > 0:
        add_commander_experience(d, v)
    return True


def _grant_package(d, pkg):
    """把 package 落账：四资源走 add_wallet（explore_info 钱包锚），gem/core/
    user_exp 落 user_info，道具/枪/家具按 id 建行，制服落 commander_uniform_info。

    制服行（2026-10-14 侦察新增）：客户端 GameData::ReadUserInfo（VA 0x210c6d4）
    在 0x211b4dc 读 'commander_uniform_info' → 逐元素 new CommanderUniform(JsonData)
    （0x3cd2bf8，键 user_id/commander_uniform_id(+可选 create_time/color_get)）→
    追加进静态表 +0x9d8；制服界面 CommanderUniformListController::ConvertUniformData
    （VA 0x3cd5e84）就是枚举这张表。服务端不写这行，兑换/抽奖就「扣了票没制服」。
    幂等：已有同 id 行就跳过（重复兑换/重启重放都不会叠加）。
    """
    wallet = {k: int(pkg.get(k) or 0) for k in state.WALLET_KEYS}
    if any(wallet.values()):
        state.add_wallet(d, **{k: v for k, v in wallet.items() if v})
    for k in ("gem", "core", "gem_pay"):
        v = int(pkg.get(k) or 0)
        if v:
            state.add_res(d, **{k: v})
    # user_exp 是“指挥官经验”，官方实际入账字段是 experience；
    # user_info.user_exp 不是合法字段，写它客户端重登会丢失奖励经验。
    _exp_gain = int(pkg.get("user_exp") or 0)
    if _exp_gain:
        add_commander_experience(d, _exp_gain)
    # coins 是"币种id-数量"（5079 col16，如 "1-100,2-3,3-50"）：1/2/3 =
    # user_info.coin1/2/3（与 _grant_mail_inner 同口径），其余 id 当道具发。
    for cid, cnt in _item_chunks(pkg.get("coins")):
        if cid in (1, 2, 3):
            state.add_wallet(d, **{"coin%d" % cid: cnt})
        elif cid:
            state.add_item(d, cid, cnt, source="coins")
    for iid, cnt in _item_chunks(pkg.get("item_ids")):
        state.add_item(d, iid, cnt)
    # gift（5079 col14，如 "204-1"）= 礼物，落 gift_with_user_info（与兵棋
    # 5179 gift 行同表同形：{item_id, number}；_chess_grant_gift 已实机验收）。
    for gid, cnt in _item_chunks(pkg.get("gift")):
        if gid:
            _chess_grant_gift(d, gid, cnt)
    for gid in pkg.get("gun_id") or []:
        if str(gid).isdigit() and int(gid) > 0:
            d.setdefault("gun_with_user_info", []).append(_new_gun_row(d, int(gid)))
            _gun_collect_add(d, int(gid))
    # fairy_ids（5079 col22）：活动首胜奖 31 行只有这一列（如 '26-0-100-5'），
    # 邮件行已按原始串下发；这里必须真正建 fairy_with_user_info 行，否则
    # 玩家领到的是空邮件、账本却记已发。条目格式见 _parse_fairy_reward。
    for entry in _fairy_reward_entries(pkg.get("fairy_ids")):
        fid, passive, lv, skill_lv = _parse_fairy_reward(entry)
        if fid <= 0:
            continue
        _new_fairy_row(d, fid, passive_skill=passive,
                       fairy_lv=lv, skill_lv=skill_lv)
    fur = _furniture_ids_of(pkg.get("furniture"))
    if fur:
        rows = d.setdefault("furniture_with_user_info", [])
        nid = max([int(r.get("id") or 0) for r in rows]
                  + [int(d.get("furniture_id_seq") or 0)]) + 1
        created = []
        for f in fur:
            rows.append({"id": str(nid), "dorm": "0", "x": -1, "y": -1,
                         "furniture_id": str(f)})
            created.append((nid, f))
            nid += 1
        d["furniture_id_seq"] = nid - 1
        _refresh_dorm_meta(d)
        # 回写 package 形状：客户端 Package::GetPackage 对 furniture 数组
        # 逐元素取 get_Item('dorm_with_user_id') + get_Item('furniture_id')
        # （VA 0x2795bd4-0x2795d38，元素是 **int 就抛 Instance of JsonData is
        # not a dictionary** —— 2026-10-14 实机 crashlog 实证）。这里把发出去的
        # 包替换成对象数组，dorm_with_user_id = 刚落库的实例 id。
        pkg["furniture"] = [{"dorm_with_user_id": i, "furniture_id": f}
                            for i, f in created]
    # equip_ids（5079 col15，'150' / '83,83'）：list 或 CSV 串都吃。发出去的包
    # 同时补 'equips' 整行数组 —— GetPackage 读的是 'equips'（元素进
    # Equip::.ctor，VA 0x27957d0-0x279583c），equip_ids 只是邮件行口径。
    eq = pkg.get("equip_ids")
    if isinstance(eq, (list, tuple)):
        eqs = [int(x) for x in eq if str(x).isdigit()]
    else:
        eqs = _int_csv(eq)
    if eqs:
        made = [_new_equip_row(d, eid) for eid in eqs if eid > 0]
        if made:
            pkg["equips"] = made
    for sid in str(pkg.get("skin") or "").split(","):
        if sid.strip().isdigit() and int(sid) > 0:
            state.add_skin(d, int(sid.strip()))
    cu = _uniform_ids_of(pkg.get("commander_uniform"))
    if cu:
        rows = d.setdefault("commander_uniform_info", [])
        have = {str(r.get("commander_uniform_id"))
                for r in rows if isinstance(r, dict)}
        uid = str(state.ui(d).get("id") or 0)
        for i in cu:
            if str(i) in have:
                continue
            rows.append({"user_id": uid, "commander_uniform_id": str(i),
                         "color_get": [], "get_color_num": "0",
                         "create_time": str(int(state.now()))})
    return pkg


def _prize_package(prize_id, *, require_full=False):
    """5079 奖品行 → Package 形状。

    优先用 prize_all 全列行（键集 = 官方 ex_prize 样本 17 键 + 制服旁路）；
    prize_all 无表/无行时退回 7 列投影（prize_info）的旧口径，保证不回归。
    全列版的列映射（与 prize_full 逐列对齐实证）：0 id / 2 user_exp / 3 mp /
    4 ammo / 5 mre / 6 part / 7 core / 8 gem / 9 gem_pay / 10 gun_id /
    12 item_ids / 13 furniture / 14 gift / 15 equip_ids / 16 coins /
    17 skin / 21 bp_pay / 24 commander_uniform。

    制服键**不能**进 _PKG_KEYS/_package()：邮件行要的是扁平字符串口径
    （handlers.py:1549/1939 与官方 samples 一致），默认必须「不出现该键」。
    这里的形状必须是**对象数组** [{commander_uniform_id:int},…]：
    Package::GetPackage（VA 0x2793904，block 0x2795f0c-0x279639c）先
    CheckJsonValid(json,['commander_uniform'])，空串/缺键整块跳过；再
    get_IsArray（0x2795fc0），**非数组即静默退出**；元素用 get_Int 读
    'commander_uniform_id'（对 Int 元素调 get_Item(string) 会抛
    InvalidOperationException，所以不能发 CSV 串或纯 int 数组）。
    """
    p = _package()
    row = _prize_all_row(prize_id)
    if require_full and (not isinstance(row, dict)
                         or any(k not in row for k in _PKG_KEYS)):
        return None
    if isinstance(row, dict):
        for k in ("user_exp", "mp", "ammo", "mre", "part", "core", "gem",
                  "gem_pay", "bp_pay"):
            try:
                p[k] = int(row.get(k) or 0)
            except (TypeError, ValueError):
                p[k] = 0
        for k in ("item_ids", "gift", "coins", "sangvis", "chip"):
            v = row.get(k)
            p[k] = "" if v in (None, "0") else str(v)
        sk = row.get("skin")
        p["skin"] = "" if str(sk) in ("", "0", "None") else str(sk)
        gid = str(row.get("gun_id") or "0")
        if gid.isdigit() and int(gid) > 0:
            p["gun_id"] = [int(gid)]
        # 家具按**对象数组**发（GetPackage 逐元素读 dorm_with_user_id /
        # furniture_id，纯 int 元素会抛 JsonData not a dictionary —— 实机
        # crashlog 实证）。dorm_with_user_id 这里先给 0 占位，
        # _grant_package 发奖时会回写成真实实例 id。
        p["furniture"] = [{"dorm_with_user_id": 0, "furniture_id": f}
                          for f in _int_csv(row.get("furniture"))]
        p["equip_ids"] = _int_csv(row.get("equip_ids"))
        # fairy_ids（col22，形如 '33-0' / '26-0-100-5' / '1009-0'）：5079 全表
        # 447 行非空，31 个活动首胜奖（mission_reward_tiers 的 36635 等）**只有
        # 这一列**。以前这里留空表 ⇒ 邮件行 fairy_ids='' ⇒ 玩家收到一封没有
        # 任何附件的空奖励邮件，而账本已记已发。现在保留原始条目：
        # _mission_reward_mail_row 用 _mail_csv 写出 '26-0-100-5'（与 5079/
        # 官方邮件行同口径），_grant_package 按 _parse_fairy_reward 建妖精行。
        p["fairy_ids"] = _fairy_reward_entries(row.get("fairy_ids"))
        ids = _uniform_ids(prize_id)
        if ids:
            p["commander_uniform"] = [{"commander_uniform_id": i} for i in ids]
        return p
    r = prize_rows().get(str(prize_id))
    if not r:
        return p
    for k, i in (("mp", 1), ("ammo", 2), ("mre", 3), ("part", 4)):
        p[k] = int(r[i] or 0)
    if str(r[5] or "0").isdigit() and int(r[5]) > 0:
        p["gun_id"] = [int(r[5])]
    p["item_ids"] = str(r[6] or "")
    ids = _uniform_ids(prize_id)
    if ids:
        p["commander_uniform"] = [{"commander_uniform_id": i} for i in ids]
    return p


def _item_chunks(text):
    """解析 "id-数量,id-数量" / "id-数量|id-数量" → [(id, num)]。"""
    out = []
    for chunk in str(text or "").replace("|", ",").split(","):
        chunk = chunk.strip()
        if "-" not in chunk:
            continue
        iid, _, num = chunk.partition("-")
        if iid.strip().isdigit() and num.strip().lstrip("-").isdigit():
            out.append((int(iid), int(num)))
    return out


def _ensure_plain_ack(*new_routes):
    """把端点动态补进 gfserver.PLAIN_ACK_ROUTES。

    本 ask 只允许改 handlers.py，而 gfserver 在 import handlers 之后才定义
    PLAIN_ACK_ROUTES，无法在模块加载期直接改。handler 被调用时 gfserver 已
    完整加载，因此在返回前把路由塞进它的集合即可（响应分支在 dispatch 之后
    才检查这个集合）。找不到 gfserver 模块时静默跳过（离线单测场景）。
    """
    for mod_name in ("__main__", "gfserver"):
        mod = sys.modules.get(mod_name)
        routes = getattr(mod, "PLAIN_ACK_ROUTES", None) if mod else None
        if isinstance(routes, set):
            routes.update(new_routes)


def _arg_int(value, default=0):
    """请求字段 → int：缺省/空串回 default，非数字回 None（调用方拒绝整单）。"""
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mi_int(row, key, default=0):
    """STC/L1 行取值 → int（字符串/数字都吃，坏值回 default）。"""
    try:
        return int(float((row or {}).get(key) or default))
    except (TypeError, ValueError):
        return default


def _mi_int_first(row, key, default=0):
    """STC 行里 '91275;0' / '7758;7759' 这类分号串 → 第一个正整数。

    5016.win_spot_id 有 7 行是多值串（其中 '0;8914' 的首段是 0），直接
    int() 会回落 default=0，导致这些图没有胜利点位；这里跳过 0/空段。
    """
    for part in re.split(r"[;,]", _mi_str(row, key)):
        part = part.strip()
        if part.isdigit() and int(part) > 0:
            return int(part)
    return default


def _mi_str(row, key, default=""):
    v = (row or {}).get(key)
    return default if v is None else str(v)


def _split_ids(text):
    """'a,b|c' → [int, ...]（只收正整数，空段/0 跳过）。"""
    out = []
    for part in re.split(r"[,|]", str(text or "")):
        part = part.strip()
        if part.isdigit() and int(part) > 0:
            out.append(int(part))
    return out


def _first_int(text, default=0):
    """条件参数串的第一个整数（"2" / "9120301:1" / "2,50" → 首值）。"""
    m = re.search(r"\d+", str(text or ""))
    return int(m.group(0)) if m else default


def _career_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _quest_period_ends(now):
    """(今日结束, 本周结束) 的 epoch 秒（北京时间周一 00:00 换周）。"""
    day_start = _bj_day_start(now)
    day_end = day_start + 86400
    days = (now + 8 * 3600) // 86400          # 1970-01-01 是周四
    week_end = day_end + (6 - (days + 3) % 7) * 86400
    return day_end, week_end


QUEST_PROGRESS_KEY = "quest_progress"


def _quest_ensure_period(d, now=None):
    """确保 quest_progress 周期与当前北京日/周一致，跨周期重置对应桶。

    2026-12-15 每周任务修复（B1.1）：
      · day != 今日结束 epoch → rec["day"]=day_end; rec["daily"]={}；
      · week != 本周结束 epoch → rec["week"]=week_end; rec["weekly"]={};
        rec["weekly_accum"]=0，并把 item_with_user_info 里 item_id=="10605"
        （5000 表 code=weekly_accumulation；官方样本 item 10605.number ==
        weekly_accumulation）的 number 置 "0"，对齐官方按周重置道具。
    返回 (rec, day_ok, week_ok)：True 表示调用前已是当前周期（未重置）。
    「week 已是本周但 weekly_accum 键缺失」的首次部署迁移不在这里补键，
    留给 quest.py::_weekly_accum_value 按领取账本基线回推。
    """
    now = state.now() if now is None else now
    day_end, week_end = _quest_period_ends(now)
    rec = d.get(QUEST_PROGRESS_KEY)
    if not isinstance(rec, dict):
        rec = d[QUEST_PROGRESS_KEY] = {}
    try:
        day_ok = int(rec.get("day") or 0) == int(day_end)
    except (TypeError, ValueError):
        day_ok = False
    if not day_ok:
        rec["day"] = int(day_end)
        rec["daily"] = {}
    try:
        week_ok = int(rec.get("week") or 0) == int(week_end)
    except (TypeError, ValueError):
        week_ok = False
    if not week_ok:
        rec["week"] = int(week_end)
        rec["weekly"] = {}
        rec["weekly_accum"] = 0
        items = d.get("item_with_user_info")
        rows = (list(items.values()) if isinstance(items, dict)
                else (items if isinstance(items, list) else []))
        for it in rows:
            if isinstance(it, dict) and str(it.get("item_id")) == "10605":
                it["number"] = "0"
    return rec, day_ok, week_ok


def _rb_tick(d, *keys, n=1):
    """在同一业务写入中累计永久生涯和 5205。只有后者受回归期限制。"""
    from .quest import _career_tick
    _career_tick(d, keys, int(n))
    info = d.get("returnback_event_info")
    if not isinstance(info, dict) or not info.get("rt_start_time") or int(n) <= 0:
        return
    from .activity import _rb_int, returnback_record_progress
    progress = info.get("rt_progress")
    if not isinstance(progress, dict):
        progress = {}
    types = set(keys)
    if "eat" in types:
        types.add("eat_gun")
    for row in _stc_zip_rows("5205"):
        if not isinstance(row, dict) or row.get("type") not in types:
            continue
        tid = _rb_int(row.get("id"))
        left = _rb_int(row.get("count")) - _rb_int(progress.get(str(tid)))
        if left > 0:
            returnback_record_progress(d, tid, min(left, int(n)))


def _quest_tick(d, *keys, n=1):
    """在 l1 的 quest_progress 里给若干 type 键 +n（daily 与 weekly 同加）。

    只在 `state.mutate(apply)` 的 apply 内调用（需要拿到可写 d）。
    返回实际累加的键列表，便于调用处留痕。
    """
    now = state.now()
    rec, _day_ok, _week_ok = _quest_ensure_period(d, now)
    hit = []
    for key in keys:
        key = str(key or "").strip()
        if not key:
            continue
        for bucket in ("daily", "weekly"):
            b = rec.get(bucket)
            if not isinstance(b, dict):
                b = rec[bucket] = {}
            try:
                cur = int(b.get(key) or 0)
            except (TypeError, ValueError):
                cur = 0
            b[key] = cur + int(n)
        hit.append(key)
    _rb_tick(d, *hit, n=n)
    return hit


def _game_config_str(name, default=""):
    """game_config_info 字符串值（键名写死在代码里）。"""
    try:
        for r in stc("game_config_info"):
            if str(r.get("parameter_name")) == name:
                return str(r.get("parameter_value") or default)
    except (OSError, TypeError):
        pass
    return default


def _uniform_ids_of(value):
    """package 里的 commander_uniform 值 → [制服id,…]（幂等入账用）。

    三种口径都吃：对象数组（_prize_package 发的）、int 数组
    （Package::AddPackageJson 兼容形）、扁平字符串 '4420,4440'（邮件行口径）。"""
    out = []
    if isinstance(value, dict):
        value = [value]
    if isinstance(value, (list, tuple)):
        for e in value:
            if isinstance(e, dict):
                v = e.get("commander_uniform_id") or e.get("id") or 0
            else:
                v = e
            s = str(v or "").strip()
            if s.isdigit() and int(s) > 0:
                out.append(int(s))
        return out
    for x in str(value or "").replace("|", ",").split(","):
        x = x.strip()
        if x.isdigit() and int(x) > 0:
            out.append(int(x))
    return out


def _prize_all_row(prize_id):
    """data/stc/prize_all.json 行 = 客户端 5079 **全 26 列**投影（11552 行，
    列名照 Cmd.StcPrize 字段序，与 prize_full 同形但覆盖全表含 12xxx 前进
    营地奖品）。2026-10-14 定案：7 列投影（prize_info）漏了 furniture(13)/
    gift(14)/equip_ids(15)/coins(16)/core(7) 等列 —— 前进营地黑市 356 个
    奖品里 190 个是家具奖，走 7 列投影组包 = 空包，买完什么都不发。"""
    try:
        rows = stc("prize_all")
    except OSError:
        return None
    if isinstance(rows, dict):
        return rows.get(str(prize_id))
    if not isinstance(rows, list):
        return None
    rec = _cache.get("prize_all_map")
    if not rec or rec[0] is not rows:      # stc() 按 mtime 缓存同一 list 对象
        m = {}
        for r in rows:
            if isinstance(r, dict):
                m[str(r.get("id"))] = r
        rec = _cache["prize_all_map"] = (rows, m)
    return rec[1].get(str(prize_id))


def _int_csv(value):
    """'7203' / '83,83' / '' → [int,…]（保持重复与顺序）。"""
    out = []
    for x in str(value or "").replace("|", ",").split(","):
        x = x.strip()
        if x.isdigit() and int(x) > 0:
            out.append(int(x))
    return out


def _fairy_reward_entries(value):
    """5079 col22 fairy_ids / 邮件行 fairy_ids → ['26-0-100-5', …]。

    值可以是 list/tuple、单个 int/str、或逗号串（邮件行口径）。条目保留原始
    'fairy_id[-passive_skill[-fairy_lv[-skill_lv]]]' 文本：邮件行要与 5079
    同口径下发，_grant_package 再按 _parse_fairy_reward 建实例。
    """
    if isinstance(value, dict):
        value = [value]
    if isinstance(value, (list, tuple)):
        raw = []
        for x in value:
            if isinstance(x, dict):
                v = (x.get("fairy_id") or x.get("id") or 0)
                parts = [str(v)]
                for k in ("passive_skill", "fairy_lv", "skill_lv"):
                    if x.get(k) not in (None, ""):
                        parts.append(str(x.get(k)))
                raw.append("-".join(parts))
            else:
                raw.append(str(x))
    else:
        raw = str(value or "").split(",")
    out = []
    for x in raw:
        s = str(x).strip()
        if s and s not in ("0", "None"):
            out.append(s)
    return out


def _parse_fairy_reward(entry):
    """fairy_ids 单项 → (fairy_id, passive_skill, fairy_lv, skill_lv)。

    格式依据 5079 全表：'18-910118' = 妖精 18 + 天赋 910118；'18-0' = 妖精
    18 + 默认天赋；'26-0-100-5' = 妖精 26 + 默认天赋 + 100 级 + 技能 5 级
    （该值只出现在活动首胜奖 31 行，见 mission_reward_tiers.json 的 36635
    等）。缺省等级/技能为 1，缺省天赋由 _fairy_default_passive_skill 决定。
    """
    parts = [p.strip() for p in str(entry or "").split("-")]

    def num(idx, default=0):
        if idx >= len(parts):
            return default
        s = parts[idx]
        return int(s) if s.lstrip("-").isdigit() else default

    fid = num(0, 0)
    if fid <= 0:
        return 0, 0, 1, 1
    passive = max(0, num(1, 0))
    lv = max(1, min(FAIRY_LV_MAX, num(2, 1) or 1))
    skill_lv = max(1, num(3, 1) or 1)
    return fid, passive, lv, skill_lv


def _uniform_ids(prize_id):
    """该 prize_id 带的制服 id 列表（data/stc/chess_uniform_prize.json =
    5079 第 24 列（0-based idx24, commander_uniform）逗号串的服务端投影，
    319 行；无表/无该行 → []）。"""
    try:
        t = stc("chess_uniform_prize")
    except OSError:
        return []
    v = t.get(str(prize_id)) if isinstance(t, dict) else None
    out = []
    for x in str(v or "").replace("|", ",").split(","):
        x = x.strip()
        if x.isdigit() and int(x) > 0:
            out.append(int(x))
    return out


def _stc_rows(name):
    """静态表行列表（缺表回 []，不抛）。"""
    try:
        table = stc(name)
    except (OSError, ValueError):
        return []
    return (table.get("rows") or []) if isinstance(table, dict) else (table or [])


def _stc_objs(name):
    """stc 表当对象数组读（缺表/形状不对回空表）。"""
    try:
        rows = stc(name)
    except OSError:
        return []
    if isinstance(rows, dict):
        rows = rows.get("rows") or []
    return rows if isinstance(rows, list) else []


def _req_int(req, key, default=0):
    try:
        return int(float((req or {}).get(key) or default))
    except (TypeError, ValueError):
        return default


def _gun_row_by_id(d, key):
    for g in d.get("gun_with_user_info") or []:
        if str(g.get("id")) == str(key):
            return g
    return None


def _fi_int(value, default=0):
    """好友数据/请求字段 → int（坏值回 default）。"""
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _prize_for_grant(prize_id, num=1):
    """可直接发放的完整 5079 奖包。份数作用于每列，选择池不能当固定奖发。"""
    pkg = _prize_package(prize_id, require_full=True)
    if not pkg or num < 1:
        return None
    row = _prize_all_row(prize_id)
    if str(row.get("gun_id") or "0") != "0" and not pkg["gun_id"]:
        return None
    if row.get("vehicle_component") or pkg["chip"]:
        # 组件要按 5218 建行，另由礼盒路径解析。不能把未落账的列算作成功。
        return None
    if any(not re.fullmatch(r"[1-9][0-9]*(?:-[0-9]+){0,3}", entry)
           for entry in pkg["fairy_ids"]):
        return None
    pkg["chip"] = []
    for k in ("user_exp", "mp", "ammo", "mre", "part", "core", "gem", "gem_pay", "bp_pay"):
        if not str(row.get(k, 0)).isdigit():
            return None
        pkg[k] *= num
    for k in ("item_ids", "gift", "coins"):
        if not pkg[k]:
            continue
        parts = _item_chunks(pkg[k])
        if (len(parts) != len(pkg[k].replace("|", ",").split(","))
                or any(i <= 0 or n <= 0 for i, n in parts)):
            return None
        pkg[k] = ",".join("%d-%d" % (i, n * num) for i, n in parts)
    for k in ("gun_id", "equip_ids", "furniture", "fairy_ids"):
        pkg[k] *= num
    if pkg["sangvis"]:
        ids = _int_csv(pkg["sangvis"])
        if not ids or len(ids) != len(pkg["sangvis"].split(",")):
            return None
        pkg["sangvis"] = ",".join(map(str, ids * num))
    return pkg if any(pkg.values()) else None


def _career_grant(d, prizes):
    """按完整 5079 行预检整批。调用方只在全部资产和 506 投影成功后提交副本。"""
    from .shop import _grant_present
    from .train import _equip_roll_spec

    def entries(raw, pattern):
        if raw in ("", 0, "0"):
            return []
        parts = str(raw).split(",")
        if not all(re.fullmatch(pattern, s) for s in parts):
            raise ValueError("invalid prize parameter")
        return parts

    scalar = ("user_exp", "mp", "ammo", "mre", "part", "gem", "core", "gem_pay", "bp_pay")
    pairs = {k: {} for k in ("item_ids", "gift", "coins")}
    specs = {"gun_id": (5005, r"[1-9][0-9]*(?:-[1-9][0-9]*-[1-5]-[0-9]+-[0-9]+)?"),
             "equip_ids": (5038, r"[1-9][0-9]*(?:-[0-9]+)?"),
             "fairy_ids": (5115, r"[1-9][0-9]*(?:-[0-9]+){0,3}"),
             "sangvis": (5094, r"[1-9][0-9]*"), "commander_uniform": (5083, r"[1-9][0-9]*")}
    parsed = {k: [] for k in specs}
    known = {}
    allowed = set(scalar) | set(pairs) | set(specs) | {"id", "name", "content", "icon"}
    pkg = _package(gem_pay=0)
    for pid in prizes:
        row = _prize_all_row(pid)
        if not row or row["id"] != pid or any(v not in ("", "0", 0)
                                              for k, v in row.items() if k not in allowed):
            raise ValueError("unsupported career prize")
        if not any(row[k] not in ("", "0", 0) for k in (*scalar, *pairs, *specs)):
            raise ValueError("empty career prize")
        for k in scalar:
            if not re.fullmatch(r"[0-9]+", str(row[k])):
                raise ValueError("invalid prize amount")
            pkg[k] += int(row[k])
        for k, amounts in pairs.items():
            for part in entries(row[k], r"[1-9][0-9]*-[1-9][0-9]*"):
                i, n = map(int, part.split("-"))
                amounts[i] = amounts.get(i, 0) + n
        for k, (table, pattern) in specs.items():
            for part in entries(row[k], pattern):
                args = tuple(map(int, part.split("-")))
                if table not in known:
                    known[table] = {r[0] for r in _stc_zip_rows(table)}
                if args[0] not in known[table]:
                    raise ValueError("unknown career reward")
                parsed[k].append(args)

    for k, amounts in pairs.items():
        pkg[k] = ",".join("%d-%d" % pair for pair in amounts.items())
    guns, eqs = parsed["gun_id"], parsed["equip_ids"]
    if any(len(a) > 1 and (a[1] > 100 or not 1 <= a[3] <= 10 or a[4] > 10) for a in guns):
        raise ValueError("invalid gun reward")
    if any(len(a) > 1 and a[1] > 10000 for a in eqs):
        raise ValueError("invalid equip reward")
    if any((len(a) >= 3 and not 1 <= a[2] <= FAIRY_LV_MAX) or
           (len(a) == 4 and not 1 <= a[3] <= 10) for a in parsed["fairy_ids"]):
        raise ValueError("invalid fairy reward")
    pkg["gun_id"] = [a[0] for a in guns]
    pkg["equip_ids"] = [a[0] for a in eqs]
    pkg["fairy_ids"] = ["-".join(map(str, a)) for a in parsed["fairy_ids"]]
    pkg["sangvis"] = ",".join(str(a[0]) for a in parsed["sangvis"])
    owned = {int(r["commander_uniform_id"]) for r in d.get("commander_uniform_info", [])}
    pkg["commander_uniform"] = [{"commander_uniform_id": a[0]}
                                for a in parsed["commander_uniform"] if a[0] not in owned]
    if not any(pkg.values()):
        raise ValueError("no new assets")
    # 两个旧构造器遇到错误容器会清空旧表，必须在发奖前拦截。
    for k, field in (("equip_ids", "equip_with_user_info"), ("fairy_ids", "fairy_with_user_info")):
        if pkg[k] and not isinstance(d.get(field, {}), dict):
            raise ValueError("invalid inventory")
    _grant_present(d, pkg)
    if guns:
        steps = {int(r["lv"]): int(r["exp"]) for r in _stc_rows("gun_exp_info")}
        for args, out, gun in zip(guns, pkg["guns"], d["gun_with_user_info"][-len(guns):], strict=True):
            if len(args) == 1:
                continue
            _, level, links, skill1, skill2 = args
            xp = sum(steps[i] for i in range(1, level))
            gun.update(gun_level=str(level), gun_exp=str(xp), number=str(links),
                       skill1=str(skill1), skill2=str(skill2))
            gun["life"] = str(_gun_max_hp(gun))
            out.update(gun_level=level, gun_exp=xp, number=links, skill1=skill1,
                       skill2=skill2, life=int(gun["life"]))
    for args, out in zip(eqs, pkg.get("equips", []), strict=True):
        if len(args) == 2:
            # 5038 的属性按万分比校准。14 的 max_level=0，10000 不能当作强化经验。
            eq = d["equip_with_user_info"][str(out["id"])]
            for k, (lo, hi) in _equip_roll_spec(args[0]).items():
                if hi > lo:
                    eq[k] = str(args[1])
                    out[k] = args[1]
    for args, out in zip(parsed["fairy_ids"], pkg.get("fairys", []), strict=True):
        fairy = d["fairy_with_user_info"][str(out["fairy_with_user_id"])]
        out.update(fairy_lv=int(fairy["fairy_lv"]), skill_lv=int(fairy["skill_lv"]))
        if len(args) == 4 and out["skill_lv"] != args[3]:
            raise ValueError("incomplete fairy reward")
    return pkg


def _grant_prize_assets(d, pkg):
    """只在直接发奖路径补齐通用 _grant_package 未处理的列。"""
    _grant_package(d, pkg)
    if pkg.get("bp_pay"):
        state.add_res(d, bp_pay=pkg["bp_pay"])
    if pkg.get("sangvis"):
        from .activity import _new_sangvis_row
        own = d.setdefault("sangvis_with_user_info", [])
        coll = d.setdefault("sangvis_capture_collect_info", [])
        made = []
        for sid in _int_csv(pkg["sangvis"]):
            unit = _new_sangvis_row(d, sid)
            own.append(unit)
            made.append(unit)
            if str(sid) not in coll:
                coll.append(str(sid))
        pkg["sangvis_list"] = made
    return pkg


def _grant_prize(d, prize_id, num=1):
    """一次发齐全列，保留商城、灰域和内核商店使用的发放清单格式。"""
    pid = str(prize_id or "0")
    if pid == "0":
        return []
    pkg = _prize_for_grant(pid, num)
    if not pkg:
        return [{"prize_missing": pid}]
    _grant_prize_assets(d, pkg)
    got = []
    res = {k: pkg[k] for k in state.WALLET_KEYS if pkg[k]}
    if res:
        got.append(res)
    if pkg["gun_id"]:
        got.append({"gun": pkg["gun_id"][0], "num": num})
    for key, kind in (("item_ids", "item"), ("gift", "gift")):
        for iid, cnt in _item_chunks(pkg[key]):
            got.append({kind: iid, "num": cnt})
    return got or [{"package": pid}]


def _gun_collect_add(d, gun_id):
    """把 gun_id 并入 user_info.gun_collect（**曾经拥有**口径，只增不减）。

    客户端 UserInfo::CalculateGunCollectRate(0x377e5e8) 按 ',' 拆串逐个
    Convert.ToInt32 查 5005；GunDevelopLog::get_isCollect(0x2425b1c) 也读
    同一集合。移除/退役/合成消耗人形不得从收集串删除。
    返回是否真的新增。
    """
    try:
        gid = int(gun_id)
    except (TypeError, ValueError):
        return False
    if gid <= 0:
        return False
    ids, seen = _gun_collect_ids(d)
    if str(gid) in seen:
        return False
    ids.append(str(gid))
    state.ui(d)[GUN_COLLECT_KEY] = ",".join(ids)
    return True


def _gun_max_hp(gun):
    import fixcost
    value = fixcost.max_life(_mi_int(gun, "gun_id"), _mi_int(gun, "gun_level", 1),
                             _mi_int(gun, "number", 1))
    return value or max(1, _mi_int(gun, "life", 1))


def _adjust_gun_hp(gun, old_max):
    # Preserve missing HP when the level, link count or model changes.
    hp = _mi_int(gun, "life")
    new_max = _gun_max_hp(gun)
    if hp > 0:
        gun["life"] = str(max(1, new_max - max(0, old_max - hp)))


def _gun_growth_cap(gun, key):
    """强化增量上限。缺少可信的成长参数时返回 None，调用方保留素材。"""
    import math
    lv = _mi_int(gun, "gun_level", 1)
    col = {"pow": 21, "rate": 22, "hit": 24, "dodge": 25}[key]
    stat = "power" if key == "pow" else key
    try:
        r = _gun_5005(_mi_int(gun, "gun_id"))
        if not r:
            return None
        growth = _game_config_str(stat + "_grow" + ("_after100" if lv > 100 else ""))
        slope, scale, denom, intercept = map(float, growth.split(","))
        coeff = next(float(t["basic_attribute_" + key]) for t in stc("gun_type_info")
                     if int(t["id"]) == int(r[9]))
        if (not all(map(math.isfinite, (slope, scale, denom, intercept, coeff)))
                or min(scale, denom, coeff) <= 0 or slope < 0):
            return None
        return max(0, math.ceil(((lv - 1) * slope + intercept) * coeff * float(r[col])
                                * float(r[30]) / scale / denom - 1e-9))
    except (OSError, ValueError, TypeError, IndexError, KeyError, StopIteration, OverflowError):
        return None


def _gun_exp_limit(tier, cap_lv):
    """缺档时按同一改造阶段的累计经验兜底。不能跳过空段导致后续档位前移。"""
    from .factory import GUN_EAT_MAX_EXP
    try:
        cap = int(_game_config_str("max_gun_exp").split(",")[tier])
        if cap > 0:
            return cap
    except (ValueError, IndexError):
        pass
    steps = {_mi_int(r, "lv"): _mi_int(r, "exp") for r in _stc_rows("gun_exp_info")
             if isinstance(r, dict)}
    if all(steps.get(lv, 0) > 0 for lv in range(1, cap_lv)):
        return sum(steps[lv] for lv in range(1, cap_lv))
    return GUN_EAT_MAX_EXP


def _advance_gun_exp(gun, gained, d=None):
    """Apply actual XP credit once, respecting MOD caps without trimming legacy XP."""
    from .battle_settle import _gun_level_by_exp, _gun_level_cap
    old = _mi_int(gun, "gun_exp")
    prev = _mi_int(gun, "gun_level", 1)
    tier = min(3, max(0, _mi_int(gun, "if_modification")))
    cap_lv = _gun_level_cap(gun)
    if prev >= cap_lv or int(gained) <= 0:
        return 0
    credited = max(0, min(int(gained), _gun_exp_limit(tier, cap_lv) - old))
    if credited <= 0:
        return 0
    total = old + credited
    lv = max(prev, min(cap_lv, _gun_level_by_exp(total)))
    gun["gun_exp"] = str(total)
    if prev < lv:
        old_max = _gun_max_hp(gun)
        gun["gun_level"] = str(lv)
        _adjust_gun_hp(gun, old_max)
        if d is not None:
            _rb_tick(d, "gun_level_up_count", n=lv - prev)
    return credited


def _new_gun_row(d, gun_id):
    """5005 → 新枪行（Lv1 基础值）。列：r[9]=type r[10]=rank r[11]=建造秒
    r[12]=baseammo r[13]=basemre r[20..25]=life/pow/rate/speed/hit/dodge。"""
    g = _gun_5005(gun_id)
    life = _gun_max_hp({"gun_id": gun_id, "gun_level": 1, "number": 1, "life": 100})
    uid = str(state.ui(d).get("id") or "")
    return {
        "id": state.next_id(d, "gun_with_user_info"),
        "user_id": uid, "gun_id": str(gun_id),
        "gun_exp": "0", "gun_level": "1", "team_id": "0",
        "if_modification": "0", "location": "0", "position": "0",
        "life": str(life),
        "ammo": str(g[12]) if g else "10",
        "mre": str(g[13]) if g else "10",
        "pow": "0",
        "hit": "0",
        "dodge": "0",
        "rate": "0",
        "skill1": "1", "skill2": "0", "fix_end_time": "0",
        "is_locked": "0", "number": "1",
        "equip1": "0", "equip2": "0", "equip3": "0", "equip4": "0",
        "favor": "500000", "max_favor": "1000000", "favor_toplimit": "1000000",
        "soul_bond": "0", "skin": "0", "can_click": "0",
        "soul_bond_time": "0", "special_effect": "0", "is_collect": "0",
    }


def _impulse_cfg(l1):
    """从脉冲反应堆（establish_type 901）行读（周期秒, 上限）。

    容错（2026-10-12 复核 G-S7）：parameter_1 两段都 > 0 **也不够**——'1:5' 会算出
    period=0，settle_impulse 随后整除 0（登录路径每次 500）；parameter_2 为负是
    truthy，会把上限变负、604 恢复永久冻结。所以两处都做「结果必须 > 0」的校验，
    不合法就保留兜底值（IMPULSE_PERIOD/IMPULSE_MAX）。"""
    period, cap = IMPULSE_PERIOD, IMPULSE_MAX
    for r in l1.get("outhouse_establish_info") or []:
        if str(r.get("establish_type")) != "901":
            continue
        try:
            p1 = str(r.get("parameter_1") or "").split(":")
            if len(p1) == 2:
                a, b = int(p1[0]), int(p1[1])
                if a > 0 and b > 0 and a // b > 0:
                    period = a // b
        except (TypeError, ValueError):
            pass
        try:
            v = int(r.get("parameter_2") or 0)
            if v > 0:
                cap = v
        except (TypeError, ValueError):
            pass
        break
    return period, cap


def settle_impulse(l1):
    """结算脉冲产出：按 last_recover_time 补枚数（封顶），返回本次补到的枚数。"""
    now = state.now()
    period, cap = _impulse_cfg(l1)
    if period <= 0:          # 兜底后仍不合法：放弃本次结算（绝不做除零）
        return 0
    for it in l1.get("item_with_user_info") or []:
        if str(it.get("item_id")) != IMPULSE_ITEM:
            continue
        try:
            base = int(it.get("last_recover_time") or 0)
            cur = int(it.get("number") or 0)
        except (TypeError, ValueError):
            return 0
        # 自愈①：存量 604 可能高于上限（旧版无封顶 / 手工改档），先写回 cap，
        # 否则 add 恒为 0、客户端一直显示超上限的数字。
        if cur > cap:
            cur = cap
            it["number"] = str(cap)
        # 自愈②：假时钟残留（last_recover_time 在未来）会让 now-base 为负、
        # 恢复永久冻结；把相位重置到 now（本次结算 0 枚，下个周期再产）。
        if base > now:
            base = now
            it["last_recover_time"] = str(now)
        if base <= 0:
            it["last_recover_time"] = str(now)
            return 0
        periods = (now - base) // period
        if periods <= 0:
            return 0
        add = min(periods, max(0, cap - cur))
        if add:
            it["number"] = str(cur + add)
        # 相位保留：计时推进到最近一个产出点，客户端的倒计时连续不重置
        it["last_recover_time"] = str(base + periods * period)
        return add
    return 0


def _impulse_due(l1):
    now = state.now()
    period, cap = _impulse_cfg(l1)
    if period <= 0:          # 同上：不合法就别把登录结算引向除零
        return False
    for it in l1.get("item_with_user_info") or []:
        if str(it.get("item_id")) != IMPULSE_ITEM:
            continue
        try:
            base = int(it.get("last_recover_time") or 0)
            cur = int(it.get("number") or 0)
        except (TypeError, ValueError):
            return False
        # 自愈也必须能触发写盘：settle_impulse 里「存量超上限写回 cap」「相位在未来
        # 重置到 now」两条修复，若这里只用「cur < cap 且到点」判定，超上限时 cur 恒
        # < cap 为假、时间戳在未来时 now-base 为负，两条自愈永远不会执行（2026-11-06
        # 复核：14 枚是手工改档修出来的，代码路径当时不可达）。先放行这两种异常。
        if cur > cap or base > now:
            return True
        # 正常产出：cur < cap 与 settle_fixes / 603 融合势能（_sangvis_bp_due）同口径：
        # 已到上限就没有可补的，不必触发一次写盘。
        return base > 0 and cur < cap and (now - base) >= period
    return False
