"""handlers.py 运营活动域原文搬运（源：server/handlers.py 快照 md5 92603f12078e98db5f6b65f12e17b673 之 1971-2487 回归活动初始化（Index/index）、3675-3929 活动抽奖/信件写·发·撤/收货地址（Event 其余 6 条）、36403-37269 回归活动（含 36946 进度记录、36976 端点两个子段）、7231-8423 铁血/通行证、39003-39329 Commander 族 7 条（2026-11-19）、36023-36402 灰域探查（Daily / StcDaily_*）接口层、_new_component_row@11275（自律作战段支撑函数，按装配指示逐字复制进本文件）；正文逐行未改，仅文件头新增；1971-2487 段尾部混入的黑卡商城 6 函数（_skin_rows/_blackcard_skins/dorm_black_exchange_list/dorm_black_exchange/dorm_compose_blackcard/dorm_decompose，原文件 2267-2484）未搬、留在原处）。"""
import json
import os
import random
import sys
import time

import daily_data
import state

from .common import l1, stc, handler, _item_num, _stc_zip_rows, _ensure_plain_ack, _quest_tick, _stc_rows, _package, _arg_int, _game_config_str, _grant_package, _prize_package
from .common import BASE, _env_int
from .common import _fi_int, _grant_prize, _gun_collect_add, _new_gun_row, _impulse_cfg, settle_impulse, _impulse_due
# TODO(收尾上提): _fi_int/_grant_prize/_gun_collect_add/_new_gun_row/_impulse_cfg/settle_impulse/_impulse_due 当前散在兄弟模块（social/shop/factory/train），装配阶段统一搬到 common.py


# ------------------------------------------- 回归活动初始化（Index/index）
# `returnback_event_info.return_back_event == 1` 是官方服务器给「长期未登录的
# 回流账号」打的活动状态标记；客户端读到它就弹主界面横幅「欢迎回来 指挥官」，
# 点进去依次请求 Returnback/userInfo、Returnback/getReturnInfo。
#
# 以前本地移植的做法是把该标记清 0（没有活动数据，不清会卡在加载画面）。
# 现在改为**在登录结算时补齐活动运行时字段**（rt_ 前缀，避免和客户端读的
# 存档键冲突），数据仍放在同一个 returnback_event_info dict 里：
#   rt_start_time / rt_end_time       活动起止（秒，start + 365 天）
#   rt_login_day / rt_active_value    当前签到天 / 累计活跃度
#   rt_login_got / rt_task_got        已领签到天 / 已领任务奖 task_id
#   rt_task_active_got / rt_fund_got  已领活跃度档位 / 基金档位（存阈值）
#   rt_avg_got                        AVG(PV) 档位（见 getAvgPrize）
#   rt_fund_available                 回归基金是否解锁
#   rt_invite_uid / rt_invite_got     邀请人 uid / 邀请奖是否已领
#   rt_progress                       {task_id: 已完成计数}
#
# 环境变量 GF_RETURNBACK=0 退回旧行为：把 return_back_event 置 0（保留开关）。
RETURNBACK_KEY = "returnback_event_info"
# 官方回归活动按 365 天兜底（rt_end_time = start + 365*86400）
RETURNBACK_DURATION = 365 * 86400
# 内容永远只有 7 天：签到 Day1-6（第 7 格是「累计签到领取」），
# 任务 page2 return_task 分 7 组（'1:1,2,3;…;7:19,20,21'）。
# 天数按 rt_start_time 起的自然日推进，超过 7 天截到 7。
RETURNBACK_DAYS = 7
# PV 跳过形态文件（可选；不存在则默认 null；见 returnback_pv_skip_mode）
RETURNBACK_PV_MODE_FILE = os.path.join(BASE, "content",
                                       "returnback_pv_mode.txt")


def _returnback_enabled():
    """GF_RETURNBACK=0 → 旧行为（清零标记）；默认开启回归活动。支持 event_control 覆盖。"""
    try:
        import event_control
        ov = event_control.returnback_override()
        if ov == "off":
            return False
        if ov == "on":
            return True
    except Exception:
        pass
    return str(os.environ.get("GF_RETURNBACK", "1")).strip() != "0"


def returnback_auto_enabled():
    """是否允许「存档本来没有回归活动」时主动点亮（**默认不允许**）。

    `return_back_event` 是**官方服务器**按「账号离线时长 + 当期活动排期」
    下发的字段；官方存档里它是 0 就代表官方判定「这个账号没有回归活动」。
    旧实现（`_returnback_due` 无条件返回 True → `settle_returnback_init`
    点亮）会让导入的官方存档凭空多出一个回归活动入口（2026-11-21 用户报：
    「我的官方账号本身是没有回归活动的，但是我把存档导入到模拟器客户端
    却显示有回归活动」）。

    现在默认只**维持**存档自带的活动（event=1），不再主动点亮；
    要测回归活动流程时设 `GF_RETURNBACK_AUTO=1` 或在活动控制面板开启。
    """
    try:
        import event_control
        ov = event_control.returnback_override()
        if ov == "on":
            return True
        if ov == "off":
            return False
    except Exception:
        pass
    return str(os.environ.get("GF_RETURNBACK_AUTO", "0")).strip() == "1"


def returnback_reset_enabled():
    """是否在登录结算里做「活动结束 → 新活动」两段重置（**默认关闭**）。

    第 6 轮实机：reset 关闭时主界面左上有一个「黄三角」badge——
    HomeController::CheckReturnRed（0x24691ac）会通过 ExButton::SetMallBade
    给 btnReturnPlayer 设置角标，这个黄三角很可能就是无文字标签的回归入口。
    因此默认关闭重置：L1 保持 return_back_event=1，不弹「欢迎回来」横幅，
    也就不会进 PlayerReturnMain/PV；直接点主界面左上黄三角/左侧
    btnReturnPlayer → HomeController::OnClickPlayerReturn（0x2465c10）→
    UGUIPrefabs/ReturnActivities/ReturnActivitiesWindows（活动主界面）。
    只有在需要重看横幅时才设 GF_RETURNBACK_RESET=1；横幅点击仍会走
    PlayerReturnMain → StartPlayPV，GLES 设备必崩，不要点。
    """
    return str(os.environ.get("GF_RETURNBACK_RESET", "0")).strip() == "1"


def returnback_pv_skip():
    """是否跳过回归活动 PV（**默认不跳过**，返回正常 getReturnInfo 回包）。

    客户端 PlayerReturnPVCtrl.RequestGetPVInfoHandle 在 getReturnInfo 成功后
    **无条件** tail-call StartPlayPV（0x22959c0）；StartPlayPV 又**无条件**
    加载 DaBao/AVGLanguage/Credits/PlayerReturn.prefab（0x2295d44）。该热更包
    的 shader blob 只有 Vulkan 变体：GLES 设备在 AssetBundle.LoadAsset 报
    "Desired shader compiler platform 5 is not available in shader blob"，
    随后加载画面冻结（2026-11-13 实机 crashlog 309-313 行）。
    第 3/4 轮实机证明 503 会触发网络重试，null 会让 PlayerReturnMain 永久
    等回调，array 仍会 StartPlayPV、empty 等同网络失败——所以默认不再跳过，
    getReturnInfo 保持协议验收要求的 {"process":{}}。
    只有需要走「横幅 → PlayerReturnMain」且愿意用 null/array/empty 诊断时，
    才设 GF_RETURNBACK_PV=0 打开跳过。
    """
    return str(os.environ.get("GF_RETURNBACK_PV", "1")).strip() == "0"


def returnback_pv_skip_mode():
    """跳过 PV 时的回包形态（GF_RETURNBACK_PV_MODE 或 mode 文件，默认 null）。

    null  : 200 + JSON null（默认；赌 tBaseRequest<T>::SuccessJsonHandler 对
            json==null 直接 return，不调用 successCallBack）
    array : 200 + JSON []（备用；若 base 对非 object 直接 return）
    object: 200 + JSON {}（仅诊断；会走 successCallBack → StartPlayPV）
    empty : 200 + 空 body（不封装；CheckWWWError 对空 text 行为未定）
    这些是第 4 轮实机要逐一排除的候选，默认选 null。
    优先级：GF_RETURNBACK_PV_MODE > content/returnback_pv_mode.txt > null。
    """
    mode = str(os.environ.get("GF_RETURNBACK_PV_MODE", "")).strip().lower()
    if not mode:
        try:
            with open(RETURNBACK_PV_MODE_FILE, encoding="utf-8") as f:
                mode = f.read().strip().lower()
        except OSError:
            mode = ""
    return mode if mode in ("null", "array", "object", "empty") else "null"


def _returnback_event(info):
    try:
        return int((info or {}).get("return_back_event") or 0)
    except (TypeError, ValueError):
        return 0


def _returnback_phase(info):
    try:
        return int((info or {}).get("rt_reset_phase") or 0)
    except (TypeError, ValueError):
        return 0


# 每次服务端进程启动后，对「已完成两段重置（phase=2）」的旧存档再武装一次
# 「结束→新活动」，否则第 3 轮之后 L1 停在 phase=2，下一次测试登录不会再弹
# 横幅（客户端本地已把上一轮横幅记为看过）。新存档初始化时直接消掉该标记。
_RB_RESET_ARMED = True


def _returnback_due(d):
    info = d.get(RETURNBACK_KEY)
    if not isinstance(info, dict):
        # 缺块：只有显式允许自动点亮（GF_RETURNBACK_AUTO=1）才创建。
        # 官方存档不会缺这一块；缺块多半是新档，凭空开活动是错的方向。
        return _returnback_enabled() and returnback_auto_enabled()
    if not _returnback_enabled():
        return _returnback_event(info) == 1       # 旧行为：待清零
    if not returnback_auto_enabled():
        # 官方存档 `return_back_event=0` = 官方判定「这个账号没有回归活动」，
        # 不点亮（2026-11-21 用户报：导入官方存档后凭空多出回归活动）。
        # 若本服此前点亮过（event=1），返回 True 让 settle 把它关掉。
        return _returnback_event(info) == 1
    if not returnback_reset_enabled():
        # 关闭重置时把旧存档修回「活动开启、phase=2」；否则若上次停在
        # phase=1/event=0（重置中途重启），活动会永远不恢复。
        if info.get("rt_start_time"):
            start = _rb_int(info.get("rt_start_time"))
            end = _rb_int(info.get("rt_end_time")) or (
                start + RETURNBACK_DURATION)
            # r45：下发的 end_time 被 _rb_display_end 钳过，与 rt_end_time
            # 恒不相等，不能再当差异信号——改比 rt_end_time 本身（缺失时
            # 仍经 or 兜底检出）。
            # 核对同一份客户端视图，兼顾跨年、跨天及旧档已领列表。
            return (_returnback_event(info) != 1
                    or _returnback_phase(info) != 2
                    or _rb_int(info.get("rt_end_time")) != end
                    or any(info.get(k) != v for k, v in _rb_official_view(info).items()))
        # 无 rt_start_time：官方导出形状（r37 device_l1.json 实测
        # return_back_event=0）或新存档，都要点亮并初始化（r42 实机修复）。
        return True
    if returnback_reset_enabled() and info.get("rt_start_time"):
        phase = _returnback_phase(info)
        if phase in (0, 1):
            return True                           # 横幅重置序列待推进
        if phase == 2 and _RB_RESET_ARMED:
            return True                           # 进程启动后的再次武装
    if _returnback_event(info) != 1:
        # 官方形状（=0）且无 rt_start_time：先点亮初始化；重置序列由
        # settle 初始化分支直接落 phase=2，不会误入横幅重置。
        return True
    return not info.get("rt_start_time")          # 已初始化 → 不用写盘


def settle_returnback_init(d):
    """初始化回归活动；旧存档先做一次「结束→新活动」横幅重置（幂等）。"""
    global _RB_RESET_ARMED
    info = d.get(RETURNBACK_KEY)
    if not isinstance(info, dict):
        if not _returnback_enabled() or not returnback_auto_enabled():
            return 0
        # 缺块：按官方实测形状补 dict（r37 device_l1.json：
        # {"return_back_event": 0, "invite_event": 0}），随后统一点亮。
        info = {"return_back_event": 0, "invite_event": 0}
        d[RETURNBACK_KEY] = info
    if not _returnback_enabled():
        if _returnback_event(info) == 1:
            info["return_back_event"] = 0
            return 1
        return 0
    if not returnback_auto_enabled():
        # 不自动点亮；把本服此前点亮过的活动关掉（官方存档本身 event=0）。
        # rt_* 数据保留不动，GF_RETURNBACK_AUTO=1 可原样恢复。
        if _returnback_event(info) == 1:
            info["return_back_event"] = 0
            return 1
        return 0
    if not returnback_reset_enabled():
        # 关闭重置：只做状态修复，不模拟活动结束。
        changed = 0
        if info.get("rt_start_time"):
            if _returnback_event(info) != 1:
                info["return_back_event"] = 1
                changed = 1
            if _returnback_phase(info) != 2:
                info["rt_reset_phase"] = 2
                changed = 1
            # 官方键视图并写（r42 第 3 轮：客户端按官方键名从 L1 重建
            # UserReturnEventData；rt_* 客户端不读）。过期窗在
            # _rb_official_sync 里重开，防 CheckEventTime 清开关。
            # 快照比对保幂等：视图无差异时不写盘（口径同 changed）。
            snap = _rb_official_snapshot(info)
            _rb_official_sync(info)
            if _rb_official_snapshot(info) != snap:
                changed = 1
            return changed
    # 客户端本地「横幅已弹」状态无法直接清：先让活动消失一次，再以新
    # start_time 重新开启（见 returnback_reset_enabled 的说明）。
    if returnback_reset_enabled() and info.get("rt_start_time"):
        phase = _returnback_phase(info)
        if phase == 2 and _RB_RESET_ARMED:
            info["return_back_event"] = 0
            info["rt_reset_phase"] = 1
            _RB_RESET_ARMED = False
            return 1
        if phase == 0:
            info["return_back_event"] = 0
            info["rt_reset_phase"] = 1
            return 1
        if phase == 1:
            start = int(state.now())
            info["return_back_event"] = 1
            info["rt_start_time"] = start
            info["rt_end_time"] = start + RETURNBACK_DURATION
            info["start_time"] = start
            info["end_time"] = start + RETURNBACK_DURATION
            info["rt_reset_phase"] = 2
            _rb_official_sync(info)
            _RB_RESET_ARMED = False
            return 1
    changed = 0
    if _returnback_event(info) != 1:
        # 官方导出形状（r37 device_l1.json 实测 return_back_event=0）与被
        # 旧本地移植清零的存档都停在这里 → CheckReturnRed 永远不亮黄三角，
        # 主界面无回归入口（r42 第 1 轮实机卡点）。开关开=1 时一律点亮；
        # GF_RETURNBACK=0 的旧行为已在上方分支单独处理并 return。
        info["return_back_event"] = 1
        changed = 1
    if info.get("rt_start_time"):
        return changed
    start = int(state.now())
    info.update({
        "rt_start_time": start,
        "rt_end_time": start + RETURNBACK_DURATION,
        # 客户端 CheckEventTime 兼容镜像（不带 rt_ 前缀）。
        "start_time": start,
        "end_time": start + RETURNBACK_DURATION,
        "rt_login_day": 1,
        "rt_active_value": 0,
        "rt_login_got": [],
        "rt_task_got": [],
        "rt_task_active_got": [],
        "rt_fund_got": [],
        "rt_fund_available": False,
        "rt_progress": {},
        "rt_invite_uid": 0,
        # 规格的 rt_ 字段清单之外、领奖幂等所需的两个标记：
        # getAvgPrize / getInvitePrize 没有对应的存档列表可写，单独记。
        "rt_avg_got": [],
        "rt_invite_got": False,
        # 横幅重置序列已完成（新存档不需要再模拟活动结束）。
        "rt_reset_phase": 2,
    })
    _rb_official_sync(info)
    _RB_RESET_ARMED = False
    return 1


def settle_returnback_init_now():
    """没差异就不写盘（与其它 settle_*_now 同口径）。"""
    if not _returnback_due(state.load()):
        return 0
    return state.mutate(settle_returnback_init,
                        "settleReturnbackInit: 回归活动初始化/横幅重置")


# 兼容旧调用名（语义已从「清零」改成「初始化」）
settle_returnback = settle_returnback_init
settle_returnback_now = settle_returnback_init_now


# ---- 活动抽奖 / 信件写·发·撤 / 收货地址（Event 其余 6 条）--------------------
# 全部是 **JSON 信封**（不是明文 ack）：响应仍由 gfserver 走
# "#" + encode_json_text 的通用分支，**不要**登记进 PLAIN_ACK_ROUTES ——
# 明文 ack 只给「客户端 AC.AuthCode::Decode 后校验 == "[]"」那类端点
# （见 _ensure_plain_ack 与 Sangvis/retireSangvis 的注释）。
# 其中 drawLottery / saveLetter / sendLetter / setShippingAddress 的
# SuccessJsonHandleData 反汇编为明文，方法体里没有任何 JsonData::get_Item
# → 响应只回合法空对象 {}，不编造字段。
EVENT_SHIPPING_KEY = "shipping_address_with_user"


def _event_flag(value):
    """请求里的布尔口径（bool / "0"/"1" / "false"/"true"）→ bool。"""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false")
    return bool(value)


def _event_letter_payload(req):
    """请求里的信件载荷 → (letter_id:int, content:str, has_send:bool)。

    字段口径有实证：typed_inventory.v2.tsv:37595-37597
    LetterData = letterId:int / content:string / hasSend:bool。
    **JSON 键名未实证**：RequsetSaveLetterData::Request（midx=110532
    VA=0x2382e10，首字节 8971d53b）与 RequsetCancelLetterData::Request
    （midx=110513 VA=0x237ff54，首字节 78a830c9）的方法体在磁盘上都是
    反作弊密文，反汇编不出 WritePropertyName 的键串，所以这里对键名
    （letterData / letterId / content / hasSend 及其下划线变体）与类型
    全部容错：取不到就回 (0, "", False)，调用方据此整体 no-op。
    """
    raw = req.get("letterData")
    if not isinstance(raw, dict):
        return 0, "", False
    try:
        lid = int(raw.get("letterId") or raw.get("letter_id") or 0)
    except (TypeError, ValueError):
        lid = 0
    return (lid, str(raw.get("content") or ""),
            _event_flag(raw.get("hasSend", raw.get("has_send"))))


def _event_letter_store(lid, content, is_send):
    """把一封信写进 L1 letter_with_user_info（行形状对齐 _letter_rows 读侧）。

    键 = letterId 字符串，值 = {letter_id:int, is_sent:"0"/"1", content:str}；
    is_sent 用 "0"/"1" 字符串存，_letter_rows 已兼容该口径并转 bool。
    """
    def apply(d):
        rows = d.get("letter_with_user_info")
        if not isinstance(rows, dict):
            rows = d["letter_with_user_info"] = {}
        row = rows.get(str(lid))
        if not isinstance(row, dict):
            row = rows[str(lid)] = {}
        row["letter_id"] = lid
        row["content"] = content
        row["is_sent"] = "1" if is_send else "0"
        return True

    return state.mutate(apply, "Event 信件写入 letterId=%d is_send=%s"
                        % (lid, is_send))


@handler("Event/drawLottery")
def event_draw_lottery(uid, req):
    """活动抽奖一次（RequestVoteLottery → 'Event/drawLottery'）。

    信封：JSON 对象（非明文 ack）。
    请求键：event_id、lottery_id（int 口径）。
    响应键：**无** —— 成功回调不解析响应体，回合法空对象 {}。
    证据：symmap.tsv RequestVoteLottery::Request midx=110498 VA=0x237d64c
    明文反汇编（0x237d6ec ldr x8,[x8,#0x568]='event_id'、0x237d738
    ldr x8,[x8,#0x708]='lottery_id'，各自后跟 JsonWriter::WritePropertyName
    0x5c31394）；URL 取 [RequestUrls+0xf10]（0x237d7c0），
    tools/_simrecon_requrls_map.out:481 static+0xf10 slot=0x7a32b78
    'Event/drawLottery'；响应 SuccessJsonHandleData midx=110499 VA=0x237d864
    明文只有 XLua DelegateBridge 桥（0x1e10198）后 ret → requiredKeys 空。

    **契约未实证，实机验证后再定形**：抽奖的扣费口径（投票票券道具 id）
    与发奖落点（客户端本地表 event_lotteryList 与 L1 的对账方式）没有任何
    反汇编或实抓证据；本服 L1 也没有 lottery_info / lottery_user_info
    （本次读 server/content/player/l1.json 实测两键均不存在）。所以这里
    **不扣费、不发奖、不落库**，只记一条 log_note 供实机对齐，回 {}。
    """
    state.log_note("Event/drawLottery event_id=%r lottery_id=%r"
                   "（骨架：未扣费未发奖，待实机定形）"
                   % (req.get("event_id"), req.get("lottery_id")))
    return {}


@handler("Event/lotteryIndex")
def event_lottery_index(uid, req):
    """活动抽奖页数据（RequestLotteryInfo → 'Event/lotteryIndex'）。

    信封：JSON **字典**（同 Event/letterIndex：客户端按字典取键，
    给标量/数组会走 LitJson 的字典断言）。
    请求键：userInfo（RequestLotteryInfo.userInfo:LotteryUserInfo，
    typed_inventory.v2.tsv:64704；LotteryUserInfo = addr:LotteryAddrInfo +
    dicVoteInfo，:39287-39288。**JSON 键名未证实**，本实现不读）。
    响应键：requiredKeys 空（回 {}）。
    证据：RequestLotteryInfo::SuccessJsonHandleData midx=109849 VA=0x2e9f5ac
    的方法体在磁盘上是反作弊密文（首 8 字节 7a7070e4 8d0b37d9，与已确认
    密文的 110530 同类），反汇编不出键名。候选键 listLotteryEventInfo /
    listLotteryBoxInfo / lottery_with_user / lottery_total_count 只有两处
    旁证：metadata.memfix.dat 的 stringLiteral 段实测存在这 4 个串；symmap.tsv
    有 XLua GameDataWrap::_g_get_listLotteryEventInfo(0x267e190) /
    _g_get_listLotteryBoxInfo(0x267e300)。它们**未被证明**是本响应读的键，
    所以不写进响应。

    **契约未实证，实机验证后再定形**：回空对象 {}（结构合法的空字典，
    不含任何编造字段）。若实机 crashlog 报缺键，再按上面候选键补空数组。
    """
    return {}


@handler("Event/saveLetter")
def event_save_letter(uid, req):
    """保存（草稿）一封信（RequsetSaveLetterData → 'Event/saveLetter'）。

    信封：JSON 对象。
    请求键：letterData（LetterData：letterId:int / content:string /
    hasSend:bool，typed_inventory.v2.tsv:37595-37597）、isSend:bool
    （:64776-64777）。**JSON 键名未实证**（Request midx=110532
    VA=0x2382e10 是密文，首字节 8971d53b），故键名容错、取不到即 no-op。
    响应键：**无**。证据：SuccessJsonHandleData midx=110533 VA=0x2383098
    明文反汇编 —— 0x2383108 ldr x20,[x19,#0x38]（letterData）、
    0x238310c ldrb w21,[x19,#0x40]（isSend）、0x238311c strb w21,[x20,#0x20]
    （写 letterData.hasSend），随后 0x2383180 bl 0x581f63c 查
    GameData.listLetterData 是否已含该 letterId、不存在则 0x23831f0
    bl 0x582006c 加入，末尾直接 ret；全程无 JsonData::get_Item → requiredKeys 空。

    服务端副作用：按 isSend 落一行进 L1 letter_with_user_info（形状与
    Event/letterIndex 的读侧 _letter_rows 对齐），下次 letterIndex 原样下发。
    本服 L1 现无该键（本次读 l1.json 实测不存在），首次写入即建空字典。
    """
    lid, content, has_send = _event_letter_payload(req)
    if lid <= 0:
        # 键名/类型取不到：不猜、不写脏行，只记日志。
        state.log_note("Event/saveLetter 请求缺 letterId，no-op req=%r"
                       % json.dumps(req, ensure_ascii=False)[:200])
        return {}
    sent = _event_flag(req.get("isSend")) or has_send
    _event_letter_store(lid, content, sent)
    return {}


@handler("Event/sendLetter")
def event_send_letter(uid, req):
    """发送一封信（'Event/sendLetter'）。

    信封：JSON 对象。
    请求键：letterData、isSend（**推断**复用 RequsetSaveLetterData 的载荷）。
    响应键：**无**（与 saveLetter 同族，成功回调不解析响应体），回 {}。
    证据：没有独立请求类可证 —— typed_inventory.v2.tsv 全表 grep 'isSend'
    只命中 RequsetSaveLetterData(:64777)，grep 'Sand' 只命中
    RequestUrls.LetterSandData(:50351)；URL 本身是实证的：
    tools/_simrecon_requrls_map.out:513 static+0x1010 slot=0x7ab68b0
    'Event/sendLetter'（紧邻 letterIndex/saveLetter/revokeLetter 三个已核实槽）。
    全 .text 段扫 BL 到 RequsetSaveLetterData..ctor(0x2382d6c) 与
    RequsetCancelLetterData..ctor(0x237febc) 均 0 命中（构造点在被加密的
    方法体里），OPSLetterWriteController::SendLetter(99683, VA 0x359ffb4) /
    RequsetSaveLetterDataHandle(99681, VA 0x359fa68) 首字节均为密文
    （047070c5 / f0988fe7）。

    **契约未实证，实机验证后再定形**：「sendLetter 复用 RequsetSaveLetterData
    且 isSend=true」是推断而非实证。实现上仍落一行 is_sent="1" 的信，
    取不到 letterId 即 no-op，绝不编造内容。
    """
    lid, content, _has_send = _event_letter_payload(req)
    if lid <= 0:
        state.log_note("Event/sendLetter 请求缺 letterId，no-op req=%r"
                       % json.dumps(req, ensure_ascii=False)[:200])
        return {}
    # isSend 恒为 True：发送语义与 saveLetter(isSend=false) 的分叉就在这里。
    _event_letter_store(lid, content, True)
    return {}


@handler("Event/revokeLetter")
def event_revoke_letter(uid, req):
    """撤回一封未发送的信（RequsetCancelLetterData → 'Event/revokeLetter'）。

    信封：JSON 对象。
    请求键：letterData（LetterData 三字段，见 _event_letter_payload；
    只到字段级，JSON 键名未实证）。
    响应键：requiredKeys 空（回 {}）。
    证据：symmap.tsv RequsetCancelLetterData::Request midx=110513
    VA=0x237ff54（0x1dc 字节）/ SuccessJsonHandleData midx=110514
    VA=0x2380130（0xd0），两个方法体在磁盘上都是密文（首字节 78a830c9 /
    8b0260e4），反汇编不出键名；URL：tools/_simrecon_requrls_map.out:514
    static+0x1018 slot=0x7b1d0d8 'Event/revokeLetter' ↔ typed_inventory:50352
    RequestUrls.LetterCancelData。客户端入口
    OPSLetterWriteController::RequsetCancelLetterDataHandle(99693,
    VA 0x35a19ac) 方法体亦密文。

    服务端副作用：从 L1 letter_with_user_info 删掉该 letterId 行（与
    Event/letterIndex 的读侧同源）；L1 无该键或没有这一行时整体 no-op
    （先读 l1() 判定，避免无意义写盘）。
    """
    lid, _content, _has_send = _event_letter_payload(req)
    if lid <= 0:
        return {}
    rows = l1().get("letter_with_user_info")
    if not isinstance(rows, dict) or str(lid) not in rows:
        return {}

    def apply(d):
        cur = d.get("letter_with_user_info")
        if not isinstance(cur, dict):
            return False
        return cur.pop(str(lid), None) is not None

    state.mutate(apply, "Event/revokeLetter letterId=%d" % lid)
    return {}


@handler("Event/setShippingAddress")
def event_set_shipping_address(uid, req):
    """保存活动实物奖励的收货地址（RequestPushLotteryAddr → 'Event/setShippingAddress'）。

    信封：JSON 对象。
    请求键：addressee、phone_number、shipping_address（三键均为 string）。
    响应键：**无**（成功回调不解析响应体），回 {}。
    证据：RequestPushLotteryAddr::Request midx=109921 VA=0x2814fa8 明文
    反汇编 —— 0x2815048 ldr x8,[x8,#0xce8]='addressee'→[x19+0x38]、
    0x2815094 ldr x8,[x8,#0xdc0]='phone_number'→[x19+0x40]、0x28150e0
    ldr x8,[x8,#0x610]='shipping_address'→[x19+0x48]，三处后各跟一次
    0x5c31394 = LitJson.JsonWriter::WritePropertyName，
    0x2815030/0x2815130 是 WriteStartObject/WriteEndObject；URL 取
    [RequestUrls+0xf08]（0x2815168），tools/_simrecon_requrls_map.out:480
    static+0xf08 slot=0x7afdd88 ↔ typed_inventory:50318 RequestUrls.PushLotteryAddr
    （字段 n/p/a:string 见 :64705-64707）；响应
    SuccessJsonHandleData midx=109922 VA=0x281520c 明文只有 XLua
    DelegateBridge 桥（0x1e10198）后 ret → requiredKeys 空。客户端入口
    LotteryEventCtrl::PushAddr(95348, VA 0x33d6b88) 在 0x33d6c34 bl
    RequestPushLotteryAddr..ctor。

    服务端副作用：整块写入 L1 shipping_address_with_user（本服 L1 实测
    该键不存在，首次写入即建）。空串按空串存，不伪造占位值。
    """
    payload = {
        "addressee": str(req.get("addressee") or ""),
        "phone_number": str(req.get("phone_number") or ""),
        "shipping_address": str(req.get("shipping_address") or ""),
    }

    def apply(d):
        d[EVENT_SHIPPING_KEY] = dict(payload)
        return True

    state.mutate(apply, "Event/setShippingAddress addressee=%r phone=%r"
                 % (payload["addressee"], payload["phone_number"]))
    return {}


# ---------------------------------------------------------------- 回归活动
# 动作名与响应形状来源（2026-11-13 协议研究结论，见 ask）：
#   · RequestUrls 字段偏移 = 8×序号 → 字面量 "Returnback/…"（大小写严格）；
#   · userInfo 的 11 个键来自 UserReturnEventData::GetReturnData；
#   · task_info 的「天号字符串 → [{task_id,process}]」来自 InitTaskInfo
#     （0x378951c，方法体未加密），process 不是 progress；
#   · 各领奖 handler 的响应是「顶层包列表键 (+ add_active/total_active)」，
#     没有 day/prize_id 这类扁平 Return*Info 字段；包列表元素按
#     Package::GetPackage 能吃的标准 Package 形状（_prize_package）发；
#   · getReturnInfo / userInfo / checkUid 的 Success handler 方法体加密，
#     响应形状未确定 → 按规格回最小结构，留给实机校正。
#
# 规格端点名与实测动作名不一致的（getAttendancePrize/getLoginPrize 等）用
# 叠 @handler 同时注册，避免客户端真正请求的动作落到未注册兜底。
_RB_LOGIN_DAYS = 7
_RB_INVITE_PRIZE = 30059


def _rb_int(value, default=0):
    """宽松转 int。OverflowError 也要接：json.loads('1e999') 得到
    float('inf')，int(inf) 抛的是 OverflowError 而不是 ValueError
    （r42 评审实测：五个端点收到 1e999 全部 500，客户端拿不到空手响应）。"""
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _rb_req_int(req, *names):
    """请求体取整数；req 不是 dict / 缺键 / 坏值都回 0。"""
    if not isinstance(req, dict):
        return 0
    for name in names:
        if name in req:
            return _rb_int(req.get(name))
    return 0


def _rb_login_day(info):
    """当前是活动第几天（1-based，上限 RETURNBACK_DAYS）。

    按 `rt_start_time` 到现在的自然日推算，再和存档里的 `rt_login_day` 取大：
    - 取大是为了「手工作调试/旧存档值更高时不回退」；
    - 正常情况下 `rt_login_day` 恒为 1（handlers.py:2181 初始化，没有任何
      递增点），所以实际值就是自然天数。
    回归当天 = 第 1 天，满 24h = 第 2 天，依此类推，第 7 天封顶。

    r43 复查发现的缺口：`rt_login_day` 原本永不推进，客户端 UI 永远显示第
    1 天、Day2-6 永远置灰，day2-7 的签到与任务奖永久不可达（进度照常积累
    但领不到），所以这里必须由服务端推算。
    """
    info = info if isinstance(info, dict) else {}
    day = _rb_int(info.get("rt_login_day"), 1) or 1
    start = _rb_int(info.get("rt_start_time"))
    if start > 0:
        elapsed = int(state.now()) - start
        if elapsed > 0:
            day = max(day, elapsed // 86400 + 1)
    return max(1, min(day, RETURNBACK_DAYS))


def _rb_display_end(start, now):
    """给客户端的 end_time 钳到 start 所在年的 12/31 23:59:59；过期则顺延。

    客户端 PlayerReturnEventCtrl::InitTime 用语言条目「月日时」格式化，
    不带年份；365 天后的结束时间会显示成「11月13日」，与开始时间并列
    就像两天后就结束。钳到年末后始终是「12月31日」，不再歧义。
    """
    y = time.localtime(start).tm_year
    while True:
        end = int(time.mktime((y, 12, 31, 23, 59, 59, 0, 0, -1)))
        if end > now:
            return end
        y += 1


def _rb_bool(value):
    if isinstance(value, str):
        return value.strip() not in ("", "0", "false", "False")
    return bool(value)


def _rb_info(d=None):
    """returnback_event_info（缺块/坏类型回 {}，不抛）。"""
    try:
        data = state.load() if d is None else d
        info = data.get(RETURNBACK_KEY) if isinstance(data, dict) else None
        return info if isinstance(info, dict) else {}
    except Exception:                      # noqa: BLE001
        return {}


def _rb_list(info, key):
    value = info.get(key) if isinstance(info, dict) else None
    return value if isinstance(value, list) else []


def _rb_int_list(info, key):
    """rt_*_got 列表 → [int]（坏元素丢弃；inf 也只丢元素，不炸端点）。"""
    out = []
    for value in _rb_list(info, key):
        try:
            out.append(int(value))
        except (TypeError, ValueError, OverflowError):
            continue
    return out


def _rb_append_once(info, key, value):
    lst = info.get(key)
    if not isinstance(lst, list):
        lst = info[key] = []
    if value in lst:
        return False
    lst.append(value)
    return True


def _rb_active_value_now():
    try:
        return _rb_int(_rb_info().get("rt_active_value"))
    except Exception:                      # noqa: BLE001
        return 0


def _rb_live(info):
    """关闭活动保留历史，但不能继续累进度或领奖。"""
    return (isinstance(info, dict) and bool(info.get("rt_start_time"))
            and _returnback_event(info) == 1 and _returnback_enabled())


def _rb_ready():
    return _rb_live(_rb_info())


def _rb_rows(page_id):
    """5204 里 page_id 对应的行；缺表/缺页回 {}。"""
    try:
        for row in _stc_zip_rows("5204"):
            if isinstance(row, dict) and _rb_int(row.get("page_id")) == int(page_id):
                return row
    except Exception:                      # noqa: BLE001
        pass
    return {}


def _rb_pairs(text):
    """'50,30032;100,30033' → [(50, 30032), …]（活跃度阈值, 奖励 id）。"""
    out = []
    for chunk in str(text or "").split(";"):
        left, sep, right = chunk.partition(",")
        if not sep:
            continue
        threshold, prize = _rb_int(left), _rb_int(right)
        if threshold > 0 and prize > 0:
            out.append((threshold, prize))
    return out


def _rb_login_tier(day):
    """page1 '天,活跃度,奖励id' → (活跃度, 奖励id) / None。"""
    for chunk in str(_rb_rows(1).get("prize_id") or "").split(";"):
        parts = [p.strip() for p in chunk.split(",")]
        if len(parts) >= 3 and _rb_int(parts[0]) == day:
            return _rb_int(parts[1]), _rb_int(parts[2])
    return None


def _rb_task_active_tiers():
    """page2 prize_id：'50,30032;…' → [(50, 30032), …]。"""
    return _rb_pairs(_rb_rows(2).get("prize_id"))


def _rb_fund_tiers():
    """page3 prize_id：'50,30038;…' → [(50, 30038), …]。"""
    return _rb_pairs(_rb_rows(3).get("prize_id"))


def _rb_day_tasks():
    """page2 return_task：'1:1,2,3;2:4,5,6;…' → {1: [1,2,3], …}。"""
    out = {}
    for chunk in str(_rb_rows(2).get("return_task") or "").split(";"):
        day, sep, ids = chunk.partition(":")
        day = _rb_int(day)
        if not sep or day <= 0:
            continue
        arr = [int(x) for x in ids.split(",") if x.strip().isdigit()]
        if arr:
            out[day] = arr
    return out


def _rb_task_def(task_id):
    """5205 里 task_id 对应行；缺表/缺行回 {}。"""
    try:
        for row in _stc_zip_rows("5205"):
            if isinstance(row, dict) and _rb_int(row.get("id")) == task_id:
                return row
    except Exception:                      # noqa: BLE001
        pass
    return {}


def _rb_plot_tiers():
    """game_config_info.return_player_plot：'60:5:140005;…'。

    格式 = "活跃度阈值:官方档位序号:奖励id"；本地移植按 rt_active_value 从高到低
    取档，只保留 (阈值, 奖励 id)，按阈值升序返回。
    """
    out = []
    for chunk in _game_config_str("return_player_plot", "").split(";"):
        parts = [p.strip() for p in chunk.split(":")]
        if len(parts) < 3:
            continue
        threshold, prize = _rb_int(parts[0]), _rb_int(parts[2])
        if threshold > 0 and prize > 0:
            out.append((threshold, prize))
    out.sort()
    return out


def _rb_task_info(info):
    """userInfo.task_info：{天号字符串: [{task_id, process}]}，天号 1..N。"""
    progress = info.get("rt_progress") if isinstance(info, dict) else None
    if not isinstance(progress, dict):
        progress = {}
    out = {}
    for day, task_ids in sorted(_rb_day_tasks().items()):
        out[str(day)] = [
            {"task_id": tid,
             "process": _rb_int(progress.get(str(tid)))}
            for tid in task_ids
        ]
    return out


def _rb_packages(*prize_ids):
    """奖包列表（元素 = Package::GetPackage 可解析的标准 Package 形状）。"""
    out = []
    for prize_id in prize_ids:
        try:
            pkg = _prize_package(prize_id)
        except Exception:                  # noqa: BLE001
            pkg = None
        if isinstance(pkg, dict):
            out.append(pkg)
    return out


def _rb_grant_package(d, prize_id):
    """回归奖落账 + 回包共用**同一个** pkg，返回它（失败回 None）。

    r42 独立评审实测的阻断：六个 _rb_claim_* 原来走 `_grant_prize`，后者只
    按 7 列投影（id/mp/ammo/mre/part/gun_id/item_ids）落账，仅当这 7 列**全
    空**才回退 `_grant_package(_prize_package(pid))`；而回包走的是
    `_rb_packages` → `_prize_package` 全 26 列。两次独立调用不是同一个 pkg，
    混合列奖品（7 列非空 + 另带 gift/coins/gem/core）永不触发回退 ⇒ 界面
    显示发了奖、L1 里 gift/coins/gem/core 一行没加。实测中招的 8 个：
    30004(签到d1 gift) / 30005(签到d2 coins) / 30033(活跃度 gift) /
    30034(core) / 30041(基金 gift+gem) / 30042(gem) / 30043(gift) /
    30059(邀请 gift+coins+gem+core)。

    共用同一个 pkg 还有第二个必要理由：`_grant_package` 会把
    pkg['furniture'] 的 dorm_with_user_id 回写成刚落库的真实实例 id
    （handlers.py:4671）；回包若是另建的 pkg，客户端拿到的是 0 占位。
    """
    # 回归奖不能用缺列的七列后备投影结清。保留重试资格。
    pkg = _prize_package(prize_id, require_full=True)
    if not isinstance(pkg, dict) or not any(v and v != "0" for v in pkg.values()):
        return None
    _grant_package(d, pkg)
    # 与普通签到一致。通用发包不处理 bp_pay，不能在两处都加。
    if pkg.get("bp_pay"):
        state.add_res(d, bp_pay=int(pkg["bp_pay"]))
    return pkg


def _rb_resolve_tier(tiers, index):
    """index 优先按 1..N 档序号解析，否则按活跃度阈值原值匹配。"""
    if not tiers:
        return None
    if 1 <= index <= len(tiers):
        return tiers[index - 1]
    for tier in tiers:
        if tier[0] == index:
            return tier
    return None


def _rb_got_indexes(info, key, tiers):
    # rt_* 继续按门槛防重。506 的两张列表按 1 起算的 index 查找。
    got = set(_rb_int_list(info, key))
    return [i for i, (threshold, _) in enumerate(tiers, 1) if threshold in got]


def _rb_official_view(info):
    """L1 returnback_event_info 的客户端官方键视图。

    r42 第 3 轮反汇编定案：GameData::ReadUserInfo 每次读 L1 都先调
    UserReturnEventData::ResetReturnState（清开关+置空实例），再用
    LitJson 按官方键名重建 UserReturnEventData 实例——键名铁证是
    metadata 字符串字面量簇 36201-36210：return_back_event / login_day /
    active_value / fund_available / login_get_prize_list / fund_get_list /
    task_get_prize_list / active_get_prize_list / task_info / process，
    而 rt_* 前缀键在客户端 metadata 里 0 条引用（第 1/2 轮的 rt_* 字段
    客户端一个都不读）。服务端账目仍走 rt_*，本函数生成客户端视图，
    由 _rb_official_sync 在写盘前并写进 info。

    r45：end_time 走 _rb_display_end 钳到 start 所在年年末——客户端
    PlayerReturnEventCtrl::InitTime 用「月日时」语言条目格式化、不带年份，
    start+365d 的结束时间显示出来与开始时间同月同日相邻，像两天后就结束；
    fund_available 恒 True——回归基金免费解锁（客户端「激活」按钮是硬编码
    IAP，服务端收不到任何请求，rt_fund_available 全文件没有任何置 True 点）。
    """
    now = int(state.now())
    start = _rb_int(info.get("rt_start_time")) or now
    return {
        "login_day": _rb_login_day(info),
        "active_value": _rb_int(info.get("rt_active_value")),
        "fund_available": True,
        "login_get_prize_list": _rb_int_list(info, "rt_login_got"),
        "invite_user_id": _rb_int(info.get("rt_invite_uid")),
        "fund_get_list": _rb_got_indexes(info, "rt_fund_got", _rb_fund_tiers()),
        "task_get_prize_list": _rb_int_list(info, "rt_task_got"),
        "active_get_prize_list": _rb_got_indexes(info, "rt_task_active_got",
                                                _rb_task_active_tiers()),
        "task_info": _rb_task_info(info),
        "start_time": start,
        "end_time": _rb_display_end(start, now),
    }


def _rb_official_sync(info):
    """写盘前把官方键视图并写进 info；窗口过期时只延长 rt_end_time。

    CheckEventTime（0x37898b0）在 end_time < GetCurrentTimeStamp 时清
    return_back_event 开关——rt_end_time 过期必须延长，否则入口在每次
    登录解析后即被客户端关闭。
    r45：过期只延长 rt_end_time（钳到 start 年末），不再重置
    rt_start_time——重置会让 _rb_login_day 回到第 1 天，把玩家已解锁的
    Day2-7 签到/任务重新锁上。
    """
    now = int(state.now())
    if not _rb_int(info.get("rt_start_time")):
        info["rt_start_time"] = now
        info["rt_end_time"] = now + RETURNBACK_DURATION
    elif (_rb_int(info.get("rt_end_time")) or 0) <= now:
        info["rt_end_time"] = _rb_display_end(
            _rb_int(info.get("rt_start_time")), now)
    info.update(_rb_official_view(info))


_RB_OFFICIAL_KEYS = ("login_day", "active_value", "fund_available",
                     "login_get_prize_list", "fund_get_list",
                     "task_get_prize_list", "active_get_prize_list",
                     "task_info", "invite_user_id", "start_time", "end_time")


def _rb_official_snapshot(info):
    """info 中官方键实值快照（幂等判定用）——视图在 sync 前后相同
    （都从 rt_* 生成），必须比 info 里的物化键才能检出缺失。"""
    return json.dumps({k: info.get(k) for k in _RB_OFFICIAL_KEYS},
                      sort_keys=True)


def _rb_add_active(info, bonus):
    total = _rb_int(info.get("rt_active_value")) + _rb_int(bonus)
    info["rt_active_value"] = total
    return total


def _rb_claim_login(d, day):
    """签到领奖（内部，在 state.mutate 里跑）；已领/越界回 None。"""
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return None
    # day 越界闸门：客户端只把 Day2..6 置灰，服务端不校验就能直接请求
    # day=6 领大额奖。天数口径统一走 _rb_login_day（按 rt_start_time 自然日
    # 推算，r43 起不再依赖永远为 1 的 rt_login_day）。
    if day > _rb_login_day(info):
        return None
    tier = _rb_login_tier(day)
    if not tier:
        return None
    if day in _rb_int_list(info, "rt_login_got"):
        return None
    activity, prize = tier
    pkg = _rb_grant_package(d, prize)
    if pkg is None:
        return None
    _rb_append_once(info, "rt_login_got", day)
    total = _rb_add_active(info, activity)
    _rb_official_sync(info)
    return {"returnloingprize": [pkg],
            "add_active": activity, "total_active": total}


def _rb_claim_task_active(d, index):
    """活跃度档位奖（page2 prize_id 表）。"""
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return None
    tier = _rb_resolve_tier(_rb_task_active_tiers(), index)
    if not tier:
        return None
    threshold, prize = tier
    if _rb_int(info.get("rt_active_value")) < threshold:
        return None
    if threshold in _rb_int_list(info, "rt_task_active_got"):
        return None
    pkg = _rb_grant_package(d, prize)
    if pkg is None:
        return None
    _rb_append_once(info, "rt_task_active_got", threshold)
    _rb_official_sync(info)
    return {"returnquestactiveprize": [pkg],
            "return_wish_gun_event_info": []}


def _rb_claim_task(d, day, task_id):
    """单个回归任务领奖（5205.count 为达标次数）。

    请求里的 `day` 只作兼容保留、不参与判定：任务属于哪一天由 `_rb_day_tasks`
    （page2 return_task 列的 '1:1,2,3;2:4,5,6'）说了算，按 `day` 判会被 dd=0 绕过。
    """
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return None
    row = _rb_task_def(task_id)
    if not row:
        return None
    prize = _rb_int(row.get("prize_id"))
    if prize <= 0:
        return None
    need = max(1, _rb_int(row.get("count"), 1))
    if task_id in _rb_int_list(info, "rt_task_got"):
        return None
    progress = info.get("rt_progress")
    if not isinstance(progress, dict):
        progress = {}
    if _rb_int(progress.get(str(task_id))) < need:
        return None
    # 天的越界闸门：以 **task_id 实际所属的天** 为准，不信任请求里的 day。
    # 只写 `day > login_day` 会漏掉 dd=0 —— 0 > 1 为 False 直接过闸，而
    # _rb_day_tasks（30682）只收 day>0 的分组，0 不在 day_tasks 里，于是下面
    # 「day in day_tasks and task_id not in day_tasks[day]」那句也整段跳过。
    # r43 评审内存桩实测：rt_login_day=1、task4（day2，count=15）进度记 15 后，
    # 请求 {"dd":0,"task_id":4} 领到 30014 且 rt_task_got 写入 4 —— 等于把
    # 第 2-7 天的任务奖全部提前领完，还顺带提前攒 activity_bonus。
    # day_tasks 为空（5205 表没配 return_task）时退回旧行为，不做天校验。
    day_tasks = _rb_day_tasks()
    if day_tasks:
        owner_day = 0
        for day_num, ids in day_tasks.items():
            if task_id in ids:
                owner_day = day_num
                break
        if owner_day <= 0:
            return None                 # 不属于任何一天 → 拒绝
        if owner_day > _rb_login_day(info):
            return None                 # 该天还没解锁
    pkg = _rb_grant_package(d, prize)
    if pkg is None:
        return None
    _rb_append_once(info, "rt_task_got", task_id)
    total = _rb_add_active(info, row.get("activity_bonus"))
    _rb_official_sync(info)
    return {"returnquestprize": [pkg],
            "add_active": _rb_int(row.get("activity_bonus")),
            "total_active": total}


def _rb_claim_fund(d, index):
    """回归基金档位奖（page3）。

    r45 免费解锁：rt_fund_available 闸门已删——该标记只在初始化时写
    False、全文件没有置 True 点，而客户端「激活」按钮走硬编码 IAP
    （PlayerReturnFundCtrl::BuyFund → 全局现金回调），不发游戏请求，
    服务端无法在购买路径上解锁。幂等仍靠 rt_fund_got（已领阈值不再发）。
    """
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return None
    tier = _rb_resolve_tier(_rb_fund_tiers(), index)
    if not tier:
        return None
    threshold, prize = tier
    if _rb_int(info.get("rt_active_value")) < threshold:
        return None
    if threshold in _rb_int_list(info, "rt_fund_got"):
        return None
    pkg = _rb_grant_package(d, prize)
    if pkg is None:
        return None
    _rb_append_once(info, "rt_fund_got", threshold)
    _rb_official_sync(info)
    return {"returnfundactiveprize": [pkg]}


def _rb_claim_avg(d):
    """AVG/PV 档位奖（game_config_info.return_player_plot）。

    请求体为空（RequestGetReturnAvgPrize），只能按服务端 rt_active_value
    取「已达到的最高档」；**整个活动只发一次**（rt_avg_got 非空即拒绝）。
    早期实现会连续发 60/50/40/30 多档，协议验收要求第二次必须被拒或等价
    幂等，故收窄为一次。
    """
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return None
    tiers = _rb_plot_tiers()
    if not tiers:
        return None
    active = _rb_int(info.get("rt_active_value"))
    got = _rb_int_list(info, "rt_avg_got")
    if got:
        return None                     # 已领过（任意档）→ 幂等空手
    claim = None
    for threshold, prize in reversed(tiers):
        if threshold <= active:
            claim = (threshold, prize)
            break
    if not claim:
        return None
    pkg = _rb_grant_package(d, claim[1])
    if pkg is None:
        return None
    _rb_append_once(info, "rt_avg_got", claim[0])
    _rb_official_sync(info)
    return {"returnavgprize": [pkg],
            "add_active": 0, "total_active": active}


def _rb_claim_invite(d, invite_uid):
    """邀请奖（page5 prize_id，30059）；邀请人 uid 只记服务端。

    顺序有意如此：先判「已领」再落账，且 rt_invite_uid 放到最后的成功分支。
    旧版无条件先写 rt_invite_uid，导致（a）重复调用换个人邀请会把已记的
    邀请人覆盖掉（r42 评审中危项），（b）_grant_prize 失败时 uid 也已被写脏。
    """
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return None
    if invite_uid <= 0:
        return None
    if _rb_bool(info.get("rt_invite_got")):
        return None                     # 已领过：邀请人 uid 不再改写
    prize = _rb_int(_rb_rows(5).get("prize_id")) or _RB_INVITE_PRIZE
    pkg = _rb_grant_package(d, prize)
    if pkg is None:
        return None
    info["rt_invite_uid"] = invite_uid
    info["rt_invite_got"] = True
    _rb_official_sync(info)
    return {"returnInviteCodeprize": [pkg]}


# ---- 进度记录（内部；后续接 gun_level_up 等事件时在 mutate 里调用）--------
def returnback_record_progress(d, task_id, num=1):
    """给 rt_progress[task_id] 累加计数；未初始化/坏参数回 0 且不建键。"""
    info = d.get(RETURNBACK_KEY) if isinstance(d, dict) else None
    if not _rb_live(info):
        return 0
    try:
        tid = int(task_id)
        delta = int(num)
    except (TypeError, ValueError):
        return 0
    if tid <= 0:
        return 0
    progress = info.get("rt_progress")
    if not isinstance(progress, dict):
        progress = info["rt_progress"] = {}
    progress[str(tid)] = _rb_int(progress.get(str(tid))) + delta
    _rb_official_sync(info)
    return progress[str(tid)]


def returnback_record_progress_now(task_id, num=1):
    """state.mutate 包装（没有活动数据时不动盘）。"""
    if not _rb_info().get("rt_start_time"):
        return 0
    return state.mutate(
        lambda d: returnback_record_progress(d, task_id, num),
        "returnback: 任务进度 task=%s +%s" % (task_id, num))


# ---- 端点 -----------------------------------------------------------------

def _rb_empty_user_info(uid=0):
    """userInfo 的 12 键空壳（也是异常兜底，键集固定；user_id=回归玩家 uid）。"""
    return {
        "user_id": _rb_int(uid),
        "login_day": 1,
        "active_value": 0,
        "fund_available": False,
        "invite_user_id": 0,
        "login_get_prize_list": [],
        "fund_get_list": [],
        "task_get_prize_list": [],
        "active_get_prize_list": [],
        "task_info": {},
        "start_time": 0,
        "end_time": 0,
    }


def _rb_event_window(info):
    """活动时间窗（start_time/end_time）兜底。

    客户端 UserReturnEventData::CheckEventTime（0x37898b0，r42 第 2 轮
    反汇编实证）在 end_time < GameData::GetCurrentTimeStamp 时把
    GameData 的 return_back_event 开关字节清零——响应给 end_time=0
    等于每次 userInfo 响应后入口被关闭。
    r45：end_time 统一走 _rb_display_end（钳到 start 所在年年末，
    恒 > now），旧的「end<=now 就 now..now+365d」重开段删除；
    start_time 不再因过期重置（重置口径同 _rb_official_sync 的 r45
    修改：避免把 _rb_login_day 打回第 1 天）。
    """
    now = int(state.now())
    start = _rb_int((info or {}).get("rt_start_time")) or now
    return {"start_time": start, "end_time": _rb_display_end(start, now)}


@handler("Returnback/userInfo")
def returnback_user_info(uid, req):
    """回归活动总览（UserReturnEventData::GetReturnData 的 11 个键）。"""
    try:
        info = _rb_info()
        if not info:
            out = _rb_empty_user_info(uid)
            out.update(_rb_event_window(None))
            return out
        out = _rb_empty_user_info(uid)
        out.update(_rb_official_view(info))
        return out
    except Exception:                      # noqa: BLE001
        out = _rb_empty_user_info(uid)
        out.update(_rb_event_window(None))
        return out


def _rb_pv_number(value, limit=(1 << 63) - 1):
    """506 的七项都读 Int64。非法计数归零，日期还须能转成 DateTime。"""
    if type(value) is not int and not (isinstance(value, str) and value.strip().isdecimal()):
        return 0
    n = _rb_int(value)
    return n if 0 < n <= limit else 0


@handler("Returnback/getReturnInfo")
def returnback_get_return_info(uid, req):
    """506 RequestReturnPVInfo 逐个读顶层键。诊断模式由网关在 dispatch 前处理。"""
    try:
        d = state.load()
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}

    def rows(key):
        value = d.get(key)
        return value if isinstance(value, list) else []

    u = d.get("user_info")
    u = u if isinstance(u, dict) else {}
    progress = d.get("achievement_progress")
    progress = progress if isinstance(progress, dict) else {}
    num = _rb_pv_number

    # counter 含胜负，历史档缺列时至少有 win_counter。成就与关卡重叠，不相加。
    battles = sum(max(num(r.get("counter")), num(r.get("win_counter")))
                  for r in rows("mission_with_user_info") if isinstance(r, dict))
    settled = num(progress.get("mission_win")) + num(progress.get("mission_lose"))

    # 图鉴保留已退役模板，补上旧档未入图鉴的现役人形，不回写存档。
    collected = {num(x) for x in str(u.get("gun_collect") or "").split(",")}
    templates = {r[0] for r in _stc_zip_rows(5005) if r}
    bonds = []
    for gun in rows("gun_with_user_info"):
        if not isinstance(gun, dict):
            continue
        gid = num(gun.get("gun_id"))
        if not gid or (templates and gid not in templates):
            continue
        collected.add(gid)
        # 只统计普通人形实例。Wife 在 listGunInfo 按模板 ID 查找，铁血另有图鉴。
        if num(gun.get("soul_bond")) == 1:
            when = num(gun.get("soul_bond_time"))
            instance = num(gun.get("id"))
            bonds.append((not when, when, not instance, instance, gid))
    if templates:
        collected.intersection_update(templates)
    captured = {num(x) for x in rows("sangvis_capture_collect_info")}
    return {
        "first_login": num(u.get("reg_time"), 253402300799)
                       or num(u.get("last_login_time"), 253402300799),
        "battle_num": num(max(battles, settled)),
        "kill_num": num(progress.get("enemy_die")),
        "gun_num": len(collected - {0}),
        "soul_bond_gun": min(bonds)[-1] if bonds and templates else 0,
        "sangvis_num": len(captured - {0}),
        "soul_bond_num": len(bonds),
    }


@handler("Returnback/getAttendancePrize")
@handler("Returnback/getLoginPrize")
def returnback_get_attendance_prize(uid, req):
    """签到领奖。请求 {"dd":int}（实测键名 day，两者都收）。

    响应顶层键实测为 "returnloingprize"（官方拼写 loing）+ add_active /
    total_active；奖励来自 5204 page1 的「天,活跃度,奖励id」。
    """
    day = _rb_req_int(req, "dd", "day")
    out = {"returnloingprize": [], "add_active": 0,
           "total_active": _rb_active_value_now()}
    if not 1 <= day <= _RB_LOGIN_DAYS:
        return out
    if not _rb_ready():
        return out
    try:
        res = state.mutate(lambda d: _rb_claim_login(d, day),
                           "returnback: 签到领奖 day=%d" % day)
    except Exception:                      # noqa: BLE001
        res = None
    if isinstance(res, dict):
        out.update(res)
    return out


@handler("Returnback/getQuestActivePrize")
@handler("Returnback/getTaskActivePrize")
def returnback_get_quest_active_prize(uid, req):
    """活跃度档位领奖。请求 {"index":int}（1..6 档序号或活跃度阈值原值）。

    响应顶层 "returnquestactiveprize"（包列表）+ "return_wish_gun_event_info"
    （数组；本地移植没有心愿枪活动数据，回空数组）。
    """
    index = _rb_req_int(req, "index")
    out = {"returnquestactiveprize": [], "return_wish_gun_event_info": []}
    if index <= 0 or not _rb_task_active_tiers():
        return out
    if not _rb_ready():
        return out
    try:
        res = state.mutate(lambda d: _rb_claim_task_active(d, index),
                           "returnback: 活跃度档位领奖 index=%d" % index)
    except Exception:                      # noqa: BLE001
        res = None
    if isinstance(res, dict):
        out.update(res)
    return out


@handler("Returnback/getQuestPrize")
@handler("Returnback/getTaskPrize")
def returnback_get_quest_prize(uid, req):
    """单个回归任务领奖。请求 {"dd":int,"task_id":int}。

    校验 rt_progress[task_id] >= 5205.count；奖励 30011-30031；响应顶层
    "returnquestprize" + add_active / total_active。
    """
    day = _rb_req_int(req, "dd", "day")
    task_id = _rb_req_int(req, "task_id")
    out = {"returnquestprize": [], "add_active": 0,
           "total_active": _rb_active_value_now()}
    if task_id <= 0 or not _rb_task_def(task_id):
        return out
    day_tasks = _rb_day_tasks()
    if day in day_tasks and task_id not in day_tasks[day]:
        return out
    if not _rb_ready():
        return out
    try:
        res = state.mutate(lambda d: _rb_claim_task(d, day, task_id),
                           "returnback: 任务领奖 day=%d task=%d"
                           % (day, task_id))
    except Exception:                      # noqa: BLE001
        res = None
    if isinstance(res, dict):
        out.update(res)
    return out


@handler("Returnback/getFundActivePrize")
def returnback_get_fund_active_prize(uid, req):
    """回归基金档位领奖（page3 六档）。请求 {"index":int}，需 fund_available。"""
    index = _rb_req_int(req, "index")
    out = {"returnfundactiveprize": []}
    if index <= 0 or not _rb_fund_tiers():
        return out
    if not _rb_ready():
        return out
    try:
        res = state.mutate(lambda d: _rb_claim_fund(d, index),
                           "returnback: 基金档位领奖 index=%d" % index)
    except Exception:                      # noqa: BLE001
        res = None
    if isinstance(res, dict):
        out.update(res)
    return out


@handler("Returnback/getAvgPrize")
def returnback_get_avg_prize(uid, req):
    """PV/AVG 档位领奖（game_config_info.return_player_plot）。

    请求体为空（RequestGetReturnAvgPrize），按 rt_active_value 取最高可领档。
    """
    out = {"returnavgprize": [], "add_active": 0,
           "total_active": _rb_active_value_now()}
    if not _rb_plot_tiers():
        return out
    if not _rb_ready():
        return out
    try:
        res = state.mutate(_rb_claim_avg, "returnback: AVG 档位领奖")
    except Exception:                      # noqa: BLE001
        res = None
    if isinstance(res, dict):
        out.update(res)
    return out


@handler("Returnback/lookVideo")
def returnback_look_video(uid, req):
    """实测动作名（RequestGetReturnAvgPrize, td 12185）。

    研究稿：SuccessHandleData @0x2e937a4 不解析 JSON，走 WWW.get_text →
    ConnectionController::CheckONE（认 "[]"/"1"），所以必须明文 ack，
    不能挂 '#'+gzip 信封。与 getAvgPrize 共用同一发奖逻辑。
    """
    try:
        if _rb_ready():
            state.mutate(_rb_claim_avg, "returnback: lookVideo AVG 档位领奖")
    except Exception:                      # noqa: BLE001
        pass
    try:
        _ensure_plain_ack("Returnback/lookVideo")
    except Exception:                      # noqa: BLE001
        pass
    return []


@handler("Returnback/getInvitePrize")
@handler("Returnback/saveInvite")
def returnback_get_invite_prize(uid, req):
    """邀请奖励。请求 {"invite_user_id":int}；发 page5 奖励 30059。

    响应顶层 "returnInviteCodeprize"（注意小写 i）。
    """
    invite_uid = _rb_req_int(req, "invite_user_id", "uid")
    out = {"returnInviteCodeprize": []}
    if invite_uid <= 0:
        return out
    if not _rb_ready():
        return out
    try:
        res = state.mutate(lambda d: _rb_claim_invite(d, invite_uid),
                           "returnback: 邀请领奖 uid=%d" % invite_uid)
    except Exception:                      # noqa: BLE001
        res = None
    if isinstance(res, dict):
        out.update(res)
    return out


@handler("Returnback/getInviteName")
@handler("Returnback/checkUid")
def returnback_get_invite_name(uid, req):
    """邀请码校验。请求体加密不可读，响应形状未确定；规格回 {"name": ""}。"""
    try:
        return {"name": ""}
    except Exception:                      # noqa: BLE001
        return {"name": ""}


@handler("Returnback/getInviteInfo")
def returnback_get_invite_info(uid, req):
    """邀请信息。规格回 {"invite_uid": 0, "name": ""}。"""
    try:
        return {"invite_uid": 0, "name": ""}
    except Exception:                      # noqa: BLE001
        return {"invite_uid": 0, "name": ""}


@handler("Returnback/inviteInfo")
def returnback_invite_info(uid, req):
    """实测动作名（InviteUserInfo 列表）。

    研究稿：SuccessJsonHandleData @0x2e9e328 直接把**顶层 JSON 数组**逐元素
    UpdateData，元素键 invited_user_id/name/invited_active/frame_id/headpic_id。
    本地移植没有跨账号数据，回空数组。
    """
    try:
        return []
    except Exception:                      # noqa: BLE001
        return []


# ---------------------------------------------------------------- 铁血/通行证

# 铁血捕获（收归协议）静态表（tools/gen_sangvis_gasha_tables.py 抽取）：
#   sangvis_gasha.json         表 5099 Cmd.StcSangvis_gasha（159 行）
#   sangvis_gasha_reward.json  表 5100 Cmd.StcSangvis_gasha_reward（2971 行）
# 每用户池状态（剩余箱量 / 已抽次数 / 3 个区域）落在 L1 的这个键下。
SANGVIS_GASHA_KEY = "sangvis_gasha_with_user"
# sangvis_gasha_list 行的 id：官方是 DB 自增（样本 1634 / 551728 / 551729，后两个
# 恰好相差 1 且 gasha_id 也相差 1），客户端只拿它当行标识，这里给个稳定可复算的值。
SANGVIS_GASHA_ROW_BASE = 7000000
# draw_type_count 的槽位数（0 = daily/免费抽、1 = author_price 抽；2 也记 1 槽）
SANGVIS_DRAW_TYPES = 2
# 5100.reward_type → 5097（StcSangvis_type）行号：
#   1/2 = BOSS、3 = 精英、5 = 普通（5097 实测只有 1/2/3 三行）。
# 5097 列位见 data/stc/_table_meta.json 的 StcSangvis_type：
#   14=daily_successr、15=author_successr、17=exchange_num、19=trans_num。
SANGVIS_REWARD_TO_TYPE = {"1": 1, "2": 1, "3": 2, "5": 3}
SANGVIS_BOSS_REWARD_TYPES = ("1", "2")
# 捕获失败补偿（S3）：**只发 5097.trans_num**（精英/普通 "606:50"，
# BOSS "-1,-1" 回退 606:50 → 融合养成道具 606）。
# 四资源补偿已移除：game_config.sangvis_cost_res="10,10,1,1" 的客户端消费点
# 是 SangvisTeam::get_CostRes（VA 0x28a428c，铁血梯队出击消耗），与捕获失败
# 补偿无关；客户端 RequestSangvisGashaDraw::SuccessJsonHandleData 里也没有
# 任何失败补偿计算。四资源数值在客户端/数据里**没有来源**，不再下发。
# trans_num 的重复条目 "606:50,606:50" 口径未定：
#   GF_GASHA_TRANS_DUP=50（默认，同 item 取 max → 每次失败 606×50）
#   GF_GASHA_TRANS_DUP=100（两条都发 → 606×100）
SANGVIS_FAIL_ITEM_DEFAULT = ((606, 50),)
# draw_type=0（免费/试用）的每日上限：0 = 不额外限制（只记日志）；
# 免费次数上限的官方数值未定位（客户端 drawFreeBomb 一组 UI 未反汇编）。
SANGVIS_FREE_MAX = _env_int("GF_SANGVIS_FREE_MAX", 0)
# draw_type=1 且 if_event=1 走事件券（客户端从事件字典取，不是 604/605）。
# 事件券 item id **仍未定位**（unresolved）：
#   · GF_SANGVIS_EVENT_TICKET_ID=<id>：按该 id 每抽扣 1；定位后填这里即可。
#   · 未填（默认 0）时默认**拒绝** if_event=1 的抽取，避免客户端无券也能
#     无限免费抽（返回与余额不足相同的空奖形状，不落账）。
#   · GF_SANGVIS_EVENT_TICKET=1 保留旧的「只记日志、不扣券」行为（研究用）。
SANGVIS_EVENT_TICKET_ID = _env_int("GF_SANGVIS_EVENT_TICKET_ID", 0)
SANGVIS_EVENT_TICKET = os.environ.get("GF_SANGVIS_EVENT_TICKET", "0") == "1"


def _colon_pairs(text):
    """"604:1" / "1001:1,3002:9" → [(604, 1)] / [(1001, 1), (3002, 9)]。"""
    out = []
    for chunk in str(text or "").split(","):
        a, _, b = chunk.strip().partition(":")
        if a.strip().isdigit() and b.strip().isdigit():
            out.append((int(a), int(b)))
    return out


def _gasha_ts(text):
    """"2019-04-01 00:00:00" → epoch 秒。

    5099 的 start/end 是**北京时间**，样本的 start_time/end_time 正好差 8 小时
    （1554048000 ↔ "2019-04-01 00:00:00"、2143209600 ↔ "2037-12-01 00:00:00"、
    1788400800 ↔ "2026-09-03 10:00:00"、1790820000 ↔ "2026-10-01 10:00:00"，
    四个样本值全部核对一致）。
    """
    import datetime
    try:
        t = datetime.datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return 0
    return int((t - datetime.datetime(1970, 1, 1)).total_seconds()) - 8 * 3600


def sangvis_reward_map():
    """奖赏映射（5100）→ {id(str): 行}。

    列 = id / sangvis_id / reward_type / weight（tables2/_columns.json 的
    StcSangvis_gasha_reward）。`sangvis_id` 是**图鉴 id 字符串**（"2003"/"3004"/
    "1001"），与 L1 的 sangvis_capture_collect_info 元素、以及
    sangvis_with_user_info[].sangvis_id 同一命名空间。

    样本 gasha_reward 的值就是它，样本三行 21 条映射逐条核对一致：
    5100[3004].sangvis_id == "2003" → 样本行 0 的 "3004:2003"；
    5100[5008].sangvis_id == "3004" → "5008:3004"；
    5100[1515018].sangvis_id == "3010" → 行 151 的 "1515018:3010"。
    """
    return {str(r.get("id")): r for r in stc("sangvis_gasha_reward")}


def _gasha_active_pools(now):
    """当前有效的捕获池（5099 的 start <= now <= end），按 id 升序。

    2026-10-13 实况 = 0（常驻 2019→2037）+ 153/154（2026-10-01→2026-10-29）。
    """
    out = []
    for pool in stc("sangvis_gasha"):
        if _gasha_ts(pool.get("start")) <= now <= _gasha_ts(pool.get("end")):
            out.append(pool)
    out.sort(key=lambda r: int(r.get("id") or 0))
    return out


def _sangvis_collected_ids(d):
    """L1 图鉴（sangvis_capture_collect_info）→ set(str)。"""
    return {str(x) for x in (d.get("sangvis_capture_collect_info") or [])
            if str(x).strip()}


def _sangvis_owned_ids(d):
    """L1 已拥有单位（sangvis_with_user_info[].sangvis_id）→ set(str)。"""
    return {str(r.get("sangvis_id"))
            for r in (d.get("sangvis_with_user_info") or [])
            if isinstance(r, dict) and str(r.get("sangvis_id") or "").strip()}


def _gasha_sid(row):
    """5100 行 → 落库/展示的图鉴 id（多选池取第一个，与抽卡落库同口径）。"""
    ids = _sangvis_id_values((row or {}).get("sangvis_id"))
    return ids[0] if ids else ""


def _gasha_area_ok(pid, content, rmap, collected, owned, exclude):
    """区域资格：箱量>0、非 BOSS、图鉴未收集、未拥有、不在 exclude。"""
    if int(content.get(pid) or 0) <= 0:
        return False
    row = rmap.get(pid) or {}
    if str(row.get("reward_type")) in SANGVIS_BOSS_REWARD_TYPES:
        return False
    if pid in exclude:
        return False
    sid = _gasha_sid(row)
    return bool(sid) and sid not in collected and sid not in owned


def _gasha_roll_area(content, rmap, collected=None, owned=None,
                     exclude=None, unique=True):
    """抽 3 个「区域」条目 id。

    候选 = 池内还有余量、且 5100.reward_type 不是 BOSS（1/2）的条目。排除
    type 1 是样本实证：样本三行的 gasha_area（5008,3004,3004 /
    1515014,1515012,1515017 / 1523002,1525017,1525013）里从没出现过 type 1
    （type 1 是图鉴 boss，如 1001/1027）；type 2 是多选 BOSS 池（12001 等），
    同属 BOSS，一并排除。

    资格（计划 5 §2.2）：content>0、非 BOSS、5100.sangvis_id 不在
    sangvis_capture_collect_info、对应单位不在 sangvis_with_user_info；
    exclude 用于刷新时避开当前三格。`unique=True` 时尽量抽 3 个互不重复，
    合格不足 3 个才回退放宽（先放宽已收集/已拥有，再放宽 exclude，最后
    退回全部非 BOSS / 全部条目），保证 area 恒非空。
    """
    import random
    collected = {str(x) for x in (collected or ())}
    owned = {str(x) for x in (owned or ())}
    exclude = {str(x) for x in (exclude or ())}
    cand = [i for i in content
            if _gasha_area_ok(i, content, rmap, collected, owned, exclude)]
    if not cand:
        cand = [i for i in content
                if int(content[i]) > 0
                and str((rmap.get(i) or {}).get("reward_type"))
                not in SANGVIS_BOSS_REWARD_TYPES
                and i not in exclude]
    if not cand:
        cand = [i for i in content
                if int(content[i]) > 0
                and str((rmap.get(i) or {}).get("reward_type"))
                not in SANGVIS_BOSS_REWARD_TYPES]
    if not cand:
        cand = [i for i in content if int(content[i]) > 0]
    if not cand:
        return []
    if not unique:
        return [random.choice(cand) for _ in range(3)]
    # 合格条目不足 3 个时只给不重复的条目：旧实现用 random.choice 补满，
    # 会把同一个 id 填成三格（真实 L1 的 153 池就是 ['1533003',
    # '1535018','1533003']），客户端点同一格两次会拿到同一个实例。
    out = random.sample(cand, min(3, len(cand)))
    random.shuffle(out)
    return out


def _gasha_replace_slot(rec, rmap, pid, collected, owned):
    """把 area 里 pid 的一个槽位换成另一个合格条目（失败/抽空后刷新）。

    优先级：未拥有且不在当前三格 → 不在当前三格 → 未收集/未拥有（允许与
    当前三格重复）→ 放弃。返回新条目 id 或 None。
    """
    import random
    area = rec.get("area") or []
    if pid not in area:
        return None
    content = rec.get("content") or {}
    cur = set(area)

    def base(i):
        return (i != pid and int(content.get(i) or 0) > 0
                and str((rmap.get(i) or {}).get("reward_type"))
                not in SANGVIS_BOSS_REWARD_TYPES)

    def eligible(i):
        sid = _gasha_sid(rmap.get(i) or {})
        return bool(sid) and sid not in collected and sid not in owned

    def pick(pred):
        cand = [i for i in content if base(i) and pred(i)]
        return random.choice(cand) if cand else None

    new = pick(lambda i: eligible(i) and i not in cur)
    if new is None:
        new = pick(lambda i: i not in cur)
    if new is None:
        new = pick(eligible)
    if new is None:
        return None
    idx = area.index(pid)
    area[idx] = new
    # 老存档可能把同一个 id 占两格（见 _gasha_migrate_area）：只换第一个副本
    # 会让用掉的 pid 仍留在卡面上。这里顺手把其余重复的 pid 一并摘掉。
    rec["area"] = [i for k, i in enumerate(area) if i != pid or k == idx]
    return new


def _gasha_reslot(rec, rmap, pid, collected, owned, note):
    """成功捕获后刷新被抽中的槽位；单槽换不到合格目标时整体重掷。

    只用于**成功**分支：_gasha_replace_slot 在池里没有别的合格条目时返回
    None，旧调用点直接忽略返回值，导致已捕获的目标继续留在三格里（卡面可
    点、点了必然再次中同一个已拥有单位）。这里补兜底：至少把 pid 从三格摘
    掉，能重掷就重掷一套完整的三格。
    返回 area 是否改动；pid 不在三格（火神从整池抽取）时不改。
    """
    if _gasha_replace_slot(rec, rmap, pid, collected, owned) is not None:
        return True
    area = list(rec.get("area") or [])
    if pid not in area:
        return False
    kept = [i for i in area if i != pid]
    fresh = [i for i in _gasha_roll_area(rec.get("content") or {}, rmap,
                                         collected, owned,
                                         exclude=set(kept) | {pid})
             if i != pid]      # 末位兜底分支可能又把 pid 摇回来，滤掉
    if fresh:
        rec["area"] = fresh
    elif kept:
        # 池已抽干到掷不出完整三格：至少不给已捕获的条目占位。
        rec["area"] = kept
    else:
        # 三格全空且无任何余量：宁可保留原状，避免把空区域发给客户端。
        return False
    state.log_note("Sangvis/gashaDraw %s后重掷区域 area=%s"
                   % (note, json.dumps(rec["area"], ensure_ascii=False)))
    return True


def _gasha_seed(pool, rmap, collected=None, owned=None):
    """按 5099 初始值给一个池播种（内容箱量 / 0 次抽卡 / 3 个区域）。"""
    content = {str(i): int(n) for i, n in _colon_pairs(pool.get("reward_ids"))}
    return {"content": content,
            "draw_type_count": [0] * SANGVIS_DRAW_TYPES,
            "area": _gasha_roll_area(content, rmap, collected, owned),
            "area_v2": 1,
            "can_reset": "0",
            # 首次 refresh 允许无视冷却重抽一次区域（seed 时间 = now，
            # 否则刚播种就点刷新会被冷却挡住）；之后按 5099.refresh 计时。
            "refreshed": 0,
            "last_refresh_time": state.now()}


def _gasha_migrate_area(rec, rmap, collected=None, owned=None):
    """存量 gasha_area 一次性迁移（返回是否改动）。

    老存档的三格有三种毛病：同一个 id 重复占两格（真实 L1 的 153 池
    ['1533003','1535018','1533003']）、抽空/0 箱条目、BOSS 条目。这里保留
    仍然合法的条目、去重，再用 _gasha_roll_area 按「未收集/未拥有」补足，
    不改动已经合法的池；标记 area_v2 避免每次进屏都重排。
    """
    if rec.get("area_v2"):
        return False
    rec["area_v2"] = 1
    content = rec.get("content") or {}
    area = [str(x) for x in (rec.get("area") or [])]

    def ok(i):
        return (int(content.get(i) or 0) > 0
                and str((rmap.get(i) or {}).get("reward_type"))
                not in SANGVIS_BOSS_REWARD_TYPES)

    keep = []
    for i in area:
        if i not in keep and ok(i):
            keep.append(i)
    if len(keep) < 3:
        extra = _gasha_roll_area(content, rmap, collected, owned,
                                 exclude=set(keep))
        for i in extra:
            if i not in keep and ok(i):
                keep.append(i)
            if len(keep) >= 3:
                break
    if keep != area:
        rec["area"] = keep
        return True
    return False


def _gasha_state(d, pools, rmap):
    """L1 的每用户池状态 {gasha_id(str): 记录}；缺的池按 5099 初始值播种。

    只播**当前有效**的池，历史池不占 L1。播种后不自动刷新：官方样本里池 0 的
    last_refresh_time 停在 1584612416（2020-03-19），而 refresh_rate 是 259200s
    （3 天）——说明官方也没按周期自动重置；客户端只在玩家点刷新/重置时打
    Sangvis/gashaRefresh / gashaReset，所以这里播种一次，之后随抽卡递减。
    """
    st = d.get(SANGVIS_GASHA_KEY)
    if not isinstance(st, dict):
        st = d[SANGVIS_GASHA_KEY] = {}
    collected = _sangvis_collected_ids(d)
    owned = _sangvis_owned_ids(d)
    for pool in pools:
        pid = str(pool.get("id"))
        if pid not in st:
            st[pid] = _gasha_seed(pool, rmap, collected, owned)
    return st


def _sangvis_id_values(text):
    """5100.sangvis_id → 图鉴 id 列表。

    reward_type=2 的部分行是**多选池**（如 "1001,1002"、"1001,1005,1009"），
    不是单值；调用方取第一个作为展示/落库口径（客户端选择逻辑未抓包，
    见 unresolved）。
    """
    return [x.strip() for x in str(text or "").split(",")
            if x.strip().isdigit()]


def _sangvis_type_rows():
    """5097（StcSangvis_type）→ {行号(str): 行}。缺表回 {}。"""
    return {str(r[0]): r for r in _stc_rows("5097")
            if isinstance(r, (list, tuple)) and r}


def _sangvis_type_row_for(reward_type):
    """5100.reward_type → 5097 行（1/2→BOSS、3→精英、5→普通）。"""
    tid = SANGVIS_REWARD_TO_TYPE.get(str(reward_type))
    return _sangvis_type_rows().get(str(tid)) if tid else None


def _sangvis_success_rate(reward_type, draw_type):
    """5097 的万分比成功率：draw_type=2 用 author_successr（col 15），其余 daily（col 14）。

    实测三行：BOSS 2500/10000、精英 5000/10000、普通 10000/10000。
    draw_type 语义（RequestSangvisGashaDraw::SuccessJsonHandleData 0x28299d8）：
      0 = 免费/试用、1 = 普通（if_event 0/1）、2 = 火神/VIP。
    只有 2 走 author；draw_type=1 是 daily（1★100/2★50/3★25）。
    旧实现把 1/2 都当 author，已纠正。
    """
    row = _sangvis_type_row_for(reward_type)
    if row is None:
        return 10000
    col = 15 if int(draw_type or 0) == 2 else 14
    try:
        v = int(row[col] or 0)
    except (IndexError, TypeError, ValueError):
        return 10000
    return max(0, min(10000, v))


def _sangvis_trans_pairs(reward_type):
    """5097.trans_num（列 19）→ [(item, num)]；-1/空回退 606:50（推断值）。"""
    row = _sangvis_type_row_for(reward_type)
    try:
        pairs = [(i, n) for i, n in _colon_pairs(row[19])
                 if i > 0 and n > 0]
    except (IndexError, TypeError):
        pairs = []
    return pairs or list(SANGVIS_FAIL_ITEM_DEFAULT)


def _gasha_compensation(d, fails, draw_type):
    """捕获失败补偿包（S3）：只发 5097.trans_num 的融合养成道具。

    每次失败按该次 roll 到的 5100.reward_type 取 5097.trans_num；四资源补偿
    已删除（无客户端/数据来源，见常量注释）。返回 _package() 形状的包，供
    调用方作为 {"real_prize_info": pkg} 元素塞进 prize_info。

    重复条目口径由 GF_GASHA_TRANS_DUP 决定：50（默认）= 同 item 取 max，
    100 = 两条都发（累加）。跨失败始终累加。
    """
    if not fails:
        return None
    dup_sum = _env_int("GF_GASHA_TRANS_DUP", 50) >= 100
    items = {}
    rmap = sangvis_reward_map()
    for pid in fails:
        rt = str((rmap.get(pid) or {}).get("reward_type") or "")
        one = {}
        for iid, num in _sangvis_trans_pairs(rt):
            one[iid] = (one.get(iid, 0) + num) if dup_sum \
                else max(one.get(iid, 0), num)
        for iid, num in one.items():
            items[iid] = items.get(iid, 0) + num
    if not items:
        for iid, num in SANGVIS_FAIL_ITEM_DEFAULT:
            items[iid] = items.get(iid, 0) + num * len(fails)
    for iid, num in items.items():
        state.add_item(d, iid, num)
    pkg = _package()
    pkg["item_ids"] = ",".join("%d-%d" % (i, n)
                               for i, n in sorted(items.items()))
    state.log_note("Sangvis/gashaDraw 失败补偿 fails=%d type=%s dup=%s items=%s"
                   % (len(fails), draw_type, "sum" if dup_sum else "max",
                      json.dumps(items, ensure_ascii=False)))
    return pkg


def _gasha_reward_pairs(order, rmap):
    """gasha_reward 的 "条目id:图鉴id" 对。

    多选行（5100.reward_type=2，sangvis_id 形如 "1001,1002"）必须拆成多个
    独立对：旧实现直接拼 "12001:1001,1002"，客户端按逗号拆后第二段没有冒号。
    """
    out = []
    for i in order:
        row = rmap.get(i) or {}
        for sid in _sangvis_id_values(row.get("sangvis_id")):
            out.append("%s:%s" % (i, sid))
    return out


def _gasha_row(d, pool, rec, rmap):
    """5099 池行 + 每用户状态 → 官方样本口径的 sangvis_gasha_list 行。

    类型照 samples.json 的 "/index.php/1000/Sangvis/gasha"（3 行样本）：
    id / user_id / gasha_id / draw_type_count / gasha_content / gasha_area /
    gasha_reward / can_reset 都是字符串，start_time / end_time 是整数。
    last_refresh_time 样本里混着字符串（行 0）和整数（行 151/152），这里一律给
    整数 —— 客户端字段本身就是 `SanvisCaptureGasha.lastRefresgTime : int`。

    gasha_content = 该池剩余箱量（随抽卡递减；条目一个不删，计数到 0 也留着）。
    gasha_area    = 播种时抽定的 3 个区域条目 id。
    gasha_reward  = 去重后的 area ∪ 已抽过的条目，值取 5100 的 sangvis_id：
      · 样本行 0（没抽过）→ "5008:3004,3004:2003"，与样本**逐字相同**；
      · 样本行 151/152 各有 2 条落在 area ∪ 已抽之外（1513005/1515016、
        1525009/1525012），没有任何静态表依据能复现 —— 官方那两条只能是服务端
        随机补的，本实现不复刻（结果恒为样本 reward 的子集，且恒 ⊇ area）。
    """
    if not rec:
        rec = _gasha_seed(pool, rmap, _sangvis_collected_ids(d),
                          _sangvis_owned_ids(d))
    pid = str(pool.get("id"))
    cur = rec.get("content") or {}
    init = {str(i): int(n) for i, n in _colon_pairs(pool.get("reward_ids"))}
    consumed = [i for i, n in cur.items() if int(n) < int(init.get(i, 0))]
    order = []
    for i in list(rec.get("area") or []) + consumed:
        if i not in order:
            order.append(i)
    cnt = list(rec.get("draw_type_count") or [])
    while len(cnt) < SANGVIS_DRAW_TYPES:
        cnt.append(0)
    row = {
        "id": str(SANGVIS_GASHA_ROW_BASE + int(pid or 0)),
        "user_id": str(state.ui(d).get("id") or ""),
        "gasha_id": pid,
        "draw_type_count": ",".join(str(int(x or 0)) for x in cnt),
        "gasha_content": ",".join("%s:%d" % (i, int(n)) for i, n in cur.items()),
        "gasha_area": ",".join(rec.get("area") or []),
        "gasha_reward": ",".join(
            _gasha_reward_pairs(order, rmap)),
        "can_reset": str(rec.get("can_reset") or "0"),
        "last_refresh_time": int(rec.get("last_refresh_time") or 0),
        "start_time": _gasha_ts(pool.get("start")),
        "end_time": _gasha_ts(pool.get("end")),
    }
    # BOSS 动态字段（客户端 SanvisCaptureGashaRewardsDynamic 实证）：
    # bossGashaReward = 5100 条目 id、sangvisBossGunInfoId = 图鉴 id、
    # sangvisGunInfo = 28 键单位行（SangvisGun..ctor 同形）。
    # 取 content 里**第一条** reward_type ∈ {"1","2"} 的条目（含已抽到 0 的）。
    for boss_pid in cur:
        brt = str((rmap.get(boss_pid) or {}).get("reward_type") or "")
        if brt not in SANGVIS_BOSS_REWARD_TYPES:
            continue
        bsid = str((rmap.get(boss_pid) or {}).get("sangvis_id") or "")
        sids = _sangvis_id_values(bsid)
        if not sids:
            break
        try:
            row["bossGashaReward"] = int(boss_pid)
            row["sangvisBossGunInfoId"] = int(sids[0])
        except (TypeError, ValueError):
            break
        info = _new_sangvis_row(d, sids[0])
        # is_collect 按图鉴（sangvis_capture_collect_info）判断，不再无条件 1。
        info["is_collect"] = ("1" if sids[0] in _sangvis_collected_ids(d)
                              else "0")
        row["sangvisGunInfo"] = info
        break
    return row


def _gasha_resp_row(row):
    """池行摊到响应顶层（客户端 SanvisCaptureGasha::SetDynamicData 口径）。

    RequestSangvisResetGasha/RequestSangvisRefreshGasha 的
    SuccessJsonHandleData（0x282cb24 / 0x282c308）先读顶层 gasha_id
    （get_Int）定位池行，再调 SetDynamicData（0x37edab8）读顶层的
    gasha_content/gasha_reward/gasha_area/can_reset(get_Bool)/
    last_refresh_time(get_Int)。只把新行塞进 sangvis_gasha_info 时客户端
    不刷新（实机重置后仍显示 0/100，重进才变）。
    """
    out = dict(row or {})
    try:
        out["gasha_id"] = int(out.get("gasha_id") or 0)
    except (TypeError, ValueError):
        out["gasha_id"] = 0
    out["can_reset"] = str(out.get("can_reset") or "0") == "1"
    return out


@handler("Sangvis/gasha")
def sangvis_gasha(uid, req):
    """铁血捕获（收归协议）主界面。

    样本 schema（samples.json "/index.php/1000/Sangvis/gasha"，1627B）：
    event_info=[]、item_info=[604 的计数]、sangvis_gasha_list=池行数组。
    **sangvis_gasha_list 绝不能回空**：客户端 SangvisCaptureController.ChooseArea
    → RefreshAreaRandomDogUI / SangvisCaptureBossAreaController.InitWithSingleBossData
    对空表直接 NullReferenceException（crashlog 实证，回的就是
    {"event_info": [], "item_info": [{"item_id": "604", ...}], "sangvis_gasha_list": []}）。

    item_info 保持现状（只报 604 —— 官方样本也只有 604）。event_info 官方也是 []，
    照旧。响应不加 daily_free / author_free / gasha_id：官方样本里就没有这三个键。

    池行口径见 _gasha_row；每用户池状态落在 L1 的 SANGVIS_GASHA_KEY 下。
    """
    if _impulse_due(state.load()):
        state.mutate(settle_impulse, "Sangvis/gasha 电子脉冲按时间恢复")
    d = l1()
    rmap = sangvis_reward_map()
    pools = _gasha_active_pools(state.now())
    st = d.get(SANGVIS_GASHA_KEY)
    if not isinstance(st, dict) or any(str(p.get("id")) not in st for p in pools):
        # 第一次进捕获屏：播种一次（只在此时写盘）
        state.mutate(lambda dd: _gasha_state(dd, pools, rmap),
                     "Sangvis/gasha 播种捕获池 %s"
                     % ",".join(str(p.get("id")) for p in pools))
        d = state.load()
        st = d.get(SANGVIS_GASHA_KEY) or {}
    # 存量三格的迁移（重复 id / 0 箱 / BOSS）：只在新标记缺失时写一次盘。
    if any(not isinstance(r, dict) or not r.get("area_v2")
           for r in (st or {}).values()):
        def _migrate(dd):
            st2 = _gasha_state(dd, pools, rmap)
            coll = _sangvis_collected_ids(dd)
            own = _sangvis_owned_ids(dd)
            n = 0
            for r in st2.values():
                if isinstance(r, dict) and _gasha_migrate_area(r, rmap,
                                                               coll, own):
                    n += 1
            return n
        if state.mutate(_migrate, "Sangvis/gasha 区域迁移 area_v2"):
            state.log_note("Sangvis/gasha 区域迁移：清理重复/空箱/BOSS 三格")
        d = state.load()
        st = d.get(SANGVIS_GASHA_KEY) or {}
    items = []
    # 604 可能超上限（旧档无封顶 / 假时钟残留），响应侧按反应堆上限截断，
    # 与客户端「数字/上限」的显示口径一致；上限取 _impulse_cfg 的 cap。
    impulse_cap = _impulse_cfg(d)[1]
    for it in d.get("item_with_user_info", []):
        if str(it.get("item_id")) == "604":
            items.append({"item_id": "604",
                          "item_num": min(int(it.get("number", 0)),
                                          impulse_cap),
                          "last_recover_time": it.get("last_recover_time", "0")})
    return {"event_info": [],
            "item_info": items,
            "sangvis_gasha_list": [
                _gasha_row(d, p, st.get(str(p.get("id"))) or {}, rmap)
                for p in pools]}


def _new_sangvis_row(d, sangvis_id):
    """新捕获的铁血单位行（Lv1 基础值）。

    字段集 = `SangvisGun..ctor`（meta 66985，VA 0x31583c4）实际读的键，由
    keyscan 抽出：id / user_id / sangvis_id / sangvis_exp / sangvis_level /
    sangvis_advance / sangvis_resolution / sangvis_resolution_level /
    sangvis_shape_n / sangvis_is_special / skill1..3 / skill_advance /
    chip1..2 / can_click / favor / favor_toplimit / max_favor / life / sign /
    soul_bond / soul_bond_time / skin / special_effect / is_locked /
    is_collect（另有 location / position，本服既有 128 行都不带这两键，
    保持一致）。命名与 L1 既有行同口径，id 走 state.next_id。

    取值口径同 `_new_gun_row`（本仓库既有的新单位约定）：Lv1 / exp 0，
    其余取该行的最小合法值；**不臆造数值**——life 给 100（与 _new_gun_row
    查不到表时的兵底值同一常量），客户端会在自己那边按 SangvisGunInfo 重算。
    """
    uid = str(state.ui(d).get("id") or "")
    return {
        "id": state.next_id(d, "sangvis_with_user_info"),
        "user_id": uid,
        "sangvis_id": str(sangvis_id),
        "sangvis_exp": "0", "sangvis_level": "1",
        "sangvis_advance": "0", "sangvis_resolution": "1",
        "sangvis_resolution_level": "1", "sangvis_shape_n": "0",
        "sangvis_is_special": "0",
        "skill1": "1", "skill2": "0", "skill3": "0", "skill_advance": "0",
        "chip1": "0", "chip2": "0",
        "can_click": "1", "favor": "0",
        "favor_toplimit": "1000000", "max_favor": "0",
        "life": "100", "sign": "0",
        "soul_bond": "0", "soul_bond_time": "0",
        "skin": "0", "special_effect": "0",
        "is_locked": "0", "is_collect": "0",
    }


def _empty_package():
    """一个合法空 Package（键集/类型 = Package::GetPackage 逐键读取口径）。

    2026-10-20 反汇编定案（Package::GetPackage VA 0x2793904）：
      · **顶层标量 Long 键**（不是数组！）：
          gun_with_user_id   0x2794360 Contains → 0x27943b0 get_Long
          （fairys 元素的 fairy_with_user_id 也是 Long，见 0x279531c；
            本函数发空 fairys，所以这里再放一个 0 只是防御性占位）
        以前这里把两个键都发成 `[]`，get_Long 对 Array 直接抛
        `InvalidCastException: Instance of JsonData doesn't hold a long`
        ——21:20/21:24 的崩点就在这里，与 sangvis_list 的内容无关。
      · **对象数组键**（空数组安全）：guns / equips / furniture / fairys /
        commander_uniform / sangvis_list / vehicle_component_list / chip。
      · 缺键安全：每块都先 CheckJsonValid(Contains + IsArray)，缺键整块跳过；
        两个标量键给 0 时对应分支 `cbz` 直接跳过。
    """
    return {"guns": [], "equips": [], "furniture": [], "fairys": [],
            "commander_uniform": [], "sangvis_list": [],
            "vehicle_component_list": [], "chip": [],
            "gun_with_user_id": 0, "fairy_with_user_id": 0}


@handler("Sangvis/gashaDraw")
def sangvis_gasha_draw(uid, req):
    """铁血捕获抽卡（客户端 RequestSangvisGashaDraw，URL 字面量 "Sangvis/gashaDraw"）。

    请求键：gasha_id / draw_type / draw_param / if_event。

    响应键：gasha_id / prize_info / real_prize_info / sangvisPrize /
    sangvis_gasha_info / sangvis_info。

    2026-10-19 第二轮收归（draw_type 语义由 SuccessJsonHandleData
    0x28299d8 扣币分支定案）：
      · draw_type=0：免费/试用，客户端**不扣 604/605**，服务端也不扣；
        成功率仍按 5097.daily_successr。GF_SANGVIS_FREE_MAX>0 时按
        draw_type_count[0] 限制（默认 0 = 只记日志，官方上限未定位）。
      · draw_type=1：普通捕获，扣 5099.daily_price（604），成功率
        daily_successr（1★100 / 2★50 / 3★25）；if_event=1 时客户端用事件券
        （不在 604/605）：GF_SANGVIS_EVENT_TICKET_ID 已知则按 num 扣，
        未知（默认 0）时拒绝本次抽取；GF_SANGVIS_EVENT_TICKET=1 恢复
        「只记日志、不扣券」的旧行为。事件券 id 仍标 unresolved。
      · draw_type=2：火神/VIP，扣 5099.author_price（605），成功率
        author_successr（全 100%），draw_param 由客户端硬编码为 10。
      · 候选池：draw_type=2 从整池 content 抽；draw_type 0/1 只在
        gasha_area（3 个区域条目）里抽——客户端 SanvisCaptureNormal 会用
        gasha_reward 字典校验目标，抽到区域外/BOSS 会提示失败。
      · draw_type_count 槽位取 min(draw_type, 1)。
      · 先按剩余箱量加权选候选（draw_type 0/1 且 draw_param 命中当前三格
        时直接取该格），再按该条目 5100.reward_type 对应的 5097
        成功率掷骰；失败**不扣箱**，成功才扣 1（0 计数条目保留，不删键）。
      · 每次尝试（成功 + 失败）都计入 draw_type_count。
      · 每次成功或失败都替换该次 area 槽位（成功=被捕获目标下架，
        失败=换一个合格目标；优先未拥有、不在当前三格的合格条目）；
        失败不扣箱。
      · BOSS（reward_type 1/2）也建完整 28 键单位行：进 sangvisPrize。
        所有中奖单位统一进 sangvis_info（各结果页共用）；prize_info 只放
        失败补偿包（606-*），不再放单位行，避免同一实例 id 重复。响应带
        `failed`（本次失败条目 id 列表，客户端不读也无害）。抽到 BOSS
        置 can_reset=1。
      · 失败补偿只发 5097.trans_num 融合养成道具（四资源补偿已删除）。

    扣费：数量 = 每抽单价 × num（num = draw_param 仅限火神；普通/免费恒 1）；
    扣费在掷骰前一次性完成（池抽干时剩余次数不再掷骰，也不退费——与客户端
    十连的本地扣款口径一致）。
    """
    gid = str(req.get("gasha_id") or "")
    try:
        draw_type = int(req.get("draw_type") or 0)
    except (TypeError, ValueError):
        draw_type = 0
    if draw_type not in (0, 1, 2):
        draw_type = 0
    # draw_param 语义按 draw_type 分流（2026-11-06 实机标定）：
    #   · 2（火神）：draw_param 是抽数（客户端硬编码 10），clamp 到 1..10；
    #   · 0/1（免费/普通）：draw_param 是**点击的三格索引**（0 基），每次只
    #     抽 1 发，另存 sel 供后面直接选中该格。0 是合法索引，不能用
    #     `or` 兜底把它当缺省值吞掉。
    try:
        param = int(req.get("draw_param"))
    except (TypeError, ValueError):
        param = None
    if draw_type == 2:
        num = min(max(1, param if param is not None else 1), 10)
        sel = -1
    else:
        num = 1
        sel = param if param is not None else -1
    try:
        if_event = int(req.get("if_event") or 0)
    except (TypeError, ValueError):
        if_event = 0
    rmap = sangvis_reward_map()
    pools = _gasha_active_pools(state.now())
    pool = None
    for p in pools:
        if str(p.get("id")) == gid:
            pool = p
            break
    if pool is None:
        return {"gasha_id": gid, "prize_info": [], "real_prize_info": [],
                "sangvisPrize": [], "sangvis_info": [], "failed": [],
                "sangvis_gasha_info": {}}
    # 扣费口径（0x28299d8）：2=author_price(605)；1=if_event ? 事件券(不扣604/605)
    # : daily_price(604)；0=免费/试用（不扣）。事件券 id 未定位，不猜。
    if draw_type == 2:
        col = "author_price"
    elif draw_type == 1 and not if_event:
        col = "daily_price"
    else:
        col = ""
    cost_unit = list(_colon_pairs(pool.get(col))) if col else []
    cost = [(iid, cnt * num) for iid, cnt in cost_unit]
    # 事件券：id 已知则按 num 扣；未知时默认拒绝（不能无限免费抽），
    # GF_SANGVIS_EVENT_TICKET=1 可恢复旧的「只日志」行为。unresolved。
    event_cost = []
    event_unit = []
    if draw_type == 1 and if_event:
        if SANGVIS_EVENT_TICKET_ID > 0:
            event_unit = [(SANGVIS_EVENT_TICKET_ID, 1)]
            event_cost = [(SANGVIS_EVENT_TICKET_ID, num)]
            state.log_note("Sangvis/gashaDraw 事件抽取 gasha=%s num=%d："
                           "按事件券 item=%s 扣 %d"
                           % (gid, num, SANGVIS_EVENT_TICKET_ID, num))
        elif not SANGVIS_EVENT_TICKET:
            state.log_note("Sangvis/gashaDraw 事件抽取 gasha=%s num=%d：事件券 "
                           "id 未定位（GF_SANGVIS_EVENT_TICKET_ID=0），拒绝本次"
                           "抽取以免无券免费抽（GF_SANGVIS_EVENT_TICKET=1 可放行）"
                           % (gid, num))
            d0 = l1()
            rec0 = (d0.get(SANGVIS_GASHA_KEY) or {}).get(gid) or {}
            return {"gasha_id": gid, "prize_info": [], "real_prize_info": [],
                    "sangvisPrize": [], "sangvis_info": [], "failed": [],
                    "sangvis_gasha_info": _gasha_row(d0, pool, rec0, rmap)}
        else:
            state.log_note("Sangvis/gashaDraw 事件抽取 gasha=%s num=%d：客户端用"
                           "事件券，服务端放行但不扣 604/605（GF_SANGVIS_EVENT_"
                           "TICKET=1，券 id 未定位）" % (gid, num))

    def apply(d):
        st = _gasha_state(d, pools, rmap)
        rec = st.get(gid)
        if rec is None:
            return None
        if draw_type == 0 and SANGVIS_FREE_MAX > 0:
            try:
                used = int((rec.get("draw_type_count") or [0])[0] or 0)
            except (IndexError, TypeError, ValueError):
                used = 0
            if used + num > SANGVIS_FREE_MAX:
                state.log_note("Sangvis/gashaDraw 免费次数超限 gasha=%s "
                               "used=%d num=%d max=%d"
                               % (gid, used, num, SANGVIS_FREE_MAX))
                return None
        for iid, need in cost + event_cost:
            if _item_num(d, iid) < need:
                return None
        for iid, need in cost + event_cost:
            state.add_item(d, iid, -need)
        coll_list = d.setdefault("sangvis_capture_collect_info", [])
        coll_set = {str(x) for x in coll_list}
        owned_set = _sangvis_owned_ids(d)
        area = list(rec.get("area") or [])
        won, failed = [], []
        for _ in range(num):
            # 普通/免费抽取的目标必须在 gasha_area 里（客户端
            # SanvisCaptureNormal 用 gasha_reward 字典校验落点，0x294ffc8）；
            # 火神（2）从整池 content 抽。
            if draw_type == 2 or not area:
                # 火神从整池抽；旧 L1 记录没有 area 时回退整池（避免存量
                # 存档扣了费却一次都抽不出）。
                cand = [i for i, n in rec["content"].items() if int(n) > 0]
            else:
                cand = [i for i in area
                        if int(rec["content"].get(i) or 0) > 0
                        and str((rmap.get(i) or {}).get("reward_type"))
                        not in SANGVIS_BOSS_REWARD_TYPES]
                if not cand:
                    # 存量区域全是已抽空/BOSS：按 2.2 资格重建三格
                    rec["area"] = _gasha_roll_area(
                        rec["content"], rmap, coll_set, owned_set)
                    area = list(rec.get("area") or [])
                    cand = [i for i in area
                            if int(rec["content"].get(i) or 0) > 0
                            and str((rmap.get(i) or {}).get("reward_type"))
                            not in SANGVIS_BOSS_REWARD_TYPES]
            if not cand:
                break
            if draw_type in (0, 1) and 0 <= sel < len(area) \
                    and area[sel] in cand:
                # 普通/免费：客户端点的那一格就是本次目标（SanvisCaptureNormal
                # 已用 gasha_reward 校验过落点），不再掷加权随机。
                pick = area[sel]
            else:
                # 火神（2）/索引越界/该格不可抽：保持原加权随机兜底。
                pick = random.choices(
                    cand,
                    weights=[int(rec["content"][i]) for i in cand], k=1)[0]
            # 实机标定用：把本次目标选择的原始输入与结果写进日志
            # （draw_param=sel 的原始值，area=当前三格，pick=实际目标）。
            state.log_note("Sangvis/gashaDraw pick gasha=%s type=%d "
                           "draw_param=%s area=%s pick=%s"
                           % (gid, draw_type, req.get("draw_param"),
                              json.dumps(area, ensure_ascii=False), pick))
            rt = str((rmap.get(pick) or {}).get("reward_type") or "")
            if random.randint(1, 10000) <= _sangvis_success_rate(rt, draw_type):
                # 成功：显式减 1，0 计数条目保留在 gasha_content 里（客户端
                # 用 "id:0" 表示该箱已抽空；不删键，避免行 schema 抖动）。
                rec["content"][pick] = max(0, int(rec["content"][pick]) - 1)
                won.append(pick)
                sid = _gasha_sid(rmap.get(pick) or {})
                if sid:
                    coll_set.add(sid)
                    owned_set.add(sid)
                if rt in SANGVIS_BOSS_REWARD_TYPES:
                    rec["can_reset"] = "1"
                # 每次成功都把该槽位换成一个合格新目标：被捕获的目标要下架
                # （即使池里还剩同 id 的箱也不该再出现在三格里），由
                # _gasha_reslot 按「未收集/未拥有」补一个替代目标；替换不到
                # 合格目标时它会把 pid 摘掉并重掷三格。
                # pick 不在 area（火神从整池抽）时该函数直接返回 False，
                # area 同步后保持不变。
                _gasha_reslot(rec, rmap, pick, coll_set, owned_set, "成功")
                area = list(rec.get("area") or [])
            else:
                failed.append(pick)
                # 失败不扣箱；把失败槽位换成另一个合格目标（计划 5 §2.2）。
                if pick in area:
                    _gasha_replace_slot(rec, rmap, pick, coll_set, owned_set)
                    area = list(rec.get("area") or [])
        attempts = len(won) + len(failed)
        # 候选耗尽时循环会提前 break：没掷骰的次数必须退回，否则玩家付了
        # 10 连的钱只得到 1 次结果（池抽干后每次抽取都白扣 604）。
        if attempts < num:
            for iid, unit in cost_unit + event_unit:
                if unit:
                    state.add_item(d, iid, unit * (num - attempts))
            state.log_note("Sangvis/gashaDraw gasha=%s 退还未掷骰次数 "
                           "num=%d attempts=%d" % (gid, num, attempts))
        cnt = rec.setdefault("draw_type_count", [0] * SANGVIS_DRAW_TYPES)
        while len(cnt) < SANGVIS_DRAW_TYPES:
            cnt.append(0)
        slot = min(draw_type, 1)
        cnt[slot] = int(cnt[slot] or 0) + attempts
        coll = coll_list
        for pid in won:
            sid = _gasha_sid(rmap.get(pid) or {})
            if sid and sid not in coll:
                coll.append(sid)
        # BOSS 与非 BOSS 都落库（sangvis_with_user_info），并且**每个中奖条目
        # 只对应一行**：`pairs` 里 (pid, 行, is_boss) 一一对应，响应侧按它
        # 生成 sangvis_info / sangvisPrize，避免同一个实例 id 在响应里出现
        # 两次（客户端 tBaseDatas.Add 会抛「数据中存在重复id！」）。
        units, pairs = [], []
        own = d.setdefault("sangvis_with_user_info", [])
        for pid in won:
            row = rmap.get(pid) or {}
            sids = _sangvis_id_values(row.get("sangvis_id"))
            if not sids:
                continue
            # reward_type=2 的多选池只取第一个 id 落库/展示（选择逻辑未实抓）。
            sid = sids[0]
            u = _new_sangvis_row(d, sid)
            is_boss = str(row.get("reward_type")) in SANGVIS_BOSS_REWARD_TYPES
            if is_boss:
                # BOSS 行 is_collect 按图鉴判断（刚落库的 sid 已在 coll_set）。
                u["is_collect"] = "1" if sid in coll_set else "0"
            own.append(u)
            units.append(u)
            pairs.append((pid, u, is_boss))
        comp_pkg = _gasha_compensation(d, failed, draw_type)
        # 任务进度（铁血收归族，三个 type 都跳 SangvisGasha-0，见
        # carnival_goto_page_info id 230/370/231）：
        #   · sangvis_daily_retrieval —— 5188「每日收归 1 次」，普通捕获
        #     （draw_type 0/1，扣 604 每日券或免费）每掷一次骰算一次；
        #   · consume_aid —— 只有走事件券（if_event）的那次才算「消耗援助」，
        #     免费/普通券不记（避免把日常收归重复算成消耗）。
        # 火神（draw_type=2）是 605 付费抽，不属「每日收归」，不记。
        # 计数按 attempts（真掷骰次数），池抽干被 break 的那几次不算。
        if attempts > 0 and draw_type in (0, 1):
            _quest_tick(d, "sangvis_daily_retrieval", n=attempts)
            if draw_type == 1 and if_event:
                _quest_tick(d, "consume_aid", n=attempts)
        return {"won": won, "failed": failed, "attempts": attempts,
                "row": _gasha_row(d, pool, rec, rmap),
                "units": units, "pairs": pairs, "comp_pkg": comp_pkg}

    got = state.mutate(apply, "Sangvis/gashaDraw gasha=%s type=%d num=%d cost=%s"
                             % (gid, draw_type, num, json.dumps(cost)))
    if got is None:
        # 余额不足 / 池不存在：不写盘，回「没抽到」的空奖形状 + 当前池行。
        d0 = l1()
        rec0 = (d0.get(SANGVIS_GASHA_KEY) or {}).get(gid) or {}
        return {"gasha_id": gid, "prize_info": [], "real_prize_info": [],
                "sangvisPrize": [], "sangvis_info": [], "failed": [],
                "sangvis_gasha_info": _gasha_row(d0, pool, rec0, rmap)}

    # 每个中奖条目取自己那一行：不能用 dict(zip(unit_pids, units))，同一
    # pid 中两次时 dict 会把两行折成一行，两个奖包就会拿到同一个实例 id
    # → 客户端 tBaseDatas.Add 抛「数据中存在重复id！」（2026-10-20 19:10
    # crashlog 实证：12557200/12557202 在 prize_info 内重复）。
    pairs = got.get("pairs") or []

    def entry(pid, u, is_boss):
        row = rmap.get(pid) or {}
        e = {"id": int(pid), "num": 1,
             "sangvis_id": str(row.get("sangvis_id") or ""),
             "reward_type": int(row.get("reward_type") or 0)}
        if is_boss:
            sids = _sangvis_id_values(row.get("sangvis_id"))
            e["sangvisBossGunInfoId"] = int(sids[0]) if sids else 0
            if u is not None:
                e["sangvisGunInfo"] = u
        return e

    prizes = [entry(pid, u, is_boss) for pid, u, is_boss in pairs]
    boss = [e for e in prizes if e["reward_type"] in (1, 2)]
    # 渠道选择（计划 5 §2.1）：
    #   sangvis_info 不再按 draw_type 分流，**所有中奖单位**都放这里
    #   （普通/免费/火神结果页共用；draw_type=1 的 Success 页取第一个单位）。
    #   prize_info 只保留失败补偿包（606-*），不再放单位行 —— 同一实例 id
    #   同时出现在 sangvis_info 与 prize_info 会让客户端 tBaseDatas.Add
    #   抛「数据中存在重复id！」（2026-10-20 19:10 crashlog 实证）。
    #   sangvisPrize 的 BOSS 演出字段保持不变。
    info = [u for _pid, u, _is_boss in pairs]
    state.log_note("Sangvis/gashaDraw gasha=%s type=%d num=%d -> won=%s "
                   "failed=%s units=%s can_reset=%s"
                   % (gid, draw_type, num,
                      json.dumps(prizes, ensure_ascii=False),
                      json.dumps(got.get("failed") or [], ensure_ascii=False),
                      json.dumps([u.get("sangvis_id") for u in got["units"]],
                                 ensure_ascii=False),
                      got["row"].get("can_reset")))
    # prize_info：每个元素必须含 `real_prize_info` 键（值是一个 Package 形状的
    # 对象），否则客户端会走「元素当 int 查字典」的分支、查不到就打
    # "捕获返回的prize_info数据有问题"（0x282a1f8 Contains('real_prize_info')
    # → 0x282a268 Package::.ctor）。失败补偿包不含单位行，可安全追加。
    prize_pkgs = []
    if got.get("comp_pkg"):
        # 失败补偿汇总成一个包（不按每次失败拆元素，减少结果页条目）。
        prize_pkgs.append({"real_prize_info": got["comp_pkg"]})
    failed_ids = []
    for pid in got.get("failed") or []:
        try:
            failed_ids.append(int(pid))
        except (TypeError, ValueError):
            continue
    # 客户端 SanvisCaptureGasha::SetDynamicData 读的是**顶层**字段，只回嵌套
    # sangvis_gasha_info 时抽完不刷新（实机仍是旧池内容/旧 can_reset）。用现成
    # 的 _gasha_resp_row 把池行摊到顶层（gasha_id→int、can_reset→bool），
    # 同时保留嵌套 sangvis_gasha_info 与 sangvis_gasha_list（各调用方都在用）。
    out = _gasha_resp_row(got["row"])
    out.update({
        "prize_info": prize_pkgs,
        "real_prize_info": [],
        "sangvisPrize": boss,
        "sangvis_info": info,
        "failed": failed_ids,
        "sangvis_gasha_info": got["row"],
        "sangvis_gasha_list": [got["row"]],
    })
    return out


def _gasha_boss_captured(pool, rec, rmap, collected):
    """池内 BOSS 是否已捕获（5099 BOSS 条目的图鉴 id 在 L1 图鉴里）。"""
    content = (rec or {}).get("content")
    if not isinstance(content, dict):
        content = {str(i): int(n)
                   for i, n in _colon_pairs(pool.get("reward_ids"))}
    for pid in content:
        row = rmap.get(pid) or {}
        if str(row.get("reward_type")) not in SANGVIS_BOSS_REWARD_TYPES:
            continue
        sid = _gasha_sid(row)
        if sid and sid in collected:
            return True
    return False


def _gasha_refresh_left(pool, rec, now):
    """距下次可刷新还剩多少秒（首次未刷新/无冷却 → 0）。"""
    if not rec or not rec.get("refreshed"):
        return 0
    try:
        refresh = int(pool.get("refresh") or 0)
        last = int(rec.get("last_refresh_time") or 0)
    except (TypeError, ValueError):
        return 0
    if refresh <= 0:
        return 0
    return max(0, refresh - max(0, int(now) - last))


def _gasha_full_reset(d, rec, pool, rmap, now):
    """把池记录恢复成 5099 初始值（gashaRefresh type=1 / gashaReset 共用）。

    区域按 2.2 的资格过滤重建（未收集/未拥有），保证 3 个合格目标。
    """
    rec["content"] = {str(i): int(n)
                      for i, n in _colon_pairs(pool.get("reward_ids"))}
    rec["draw_type_count"] = [0] * SANGVIS_DRAW_TYPES
    rec["can_reset"] = "0"
    rec["area"] = _gasha_roll_area(rec["content"], rmap,
                                   _sangvis_collected_ids(d),
                                   _sangvis_owned_ids(d))
    rec["last_refresh_time"] = int(now)
    rec["refreshed"] = 1


@handler("Sangvis/gashaRefresh")
def sangvis_gasha_refresh(uid, req):
    """捕获屏刷新区域（实抓 mission_bodies.log:15478：
    {"gasha_id":154,"refresh_type":0}）。

    5099.refresh 是冷却秒数（本服三行实测均 259200 = 72h）。refresh_type=0
    只重抽 gasha_area（exclude 当前三格，尽量 3 个都换新）；refresh_type=1
    恢复箱量/抽卡次数/can_reset 并按资格过滤重抽区域。冷却内原样返回当前行
    （不写盘）。首次刷新（seed 后尚未刷过）放行一次，否则「刚进捕获屏点
    刷新」会被自己播种的 last_refresh_time 挡住。

    响应按客户端 RequestSangvisRefreshGasha 的 JSON 解析口径给
    gasha_id / sangvis_gasha_info / sangvis_gasha_list；另带
    last_refresh_time 与 refresh_left（排查用，客户端不读也无害）。
    """
    gid = str(req.get("gasha_id") or "")
    try:
        refresh_type = int(req.get("refresh_type") or 0)
    except (TypeError, ValueError):
        refresh_type = 0
    rmap = sangvis_reward_map()
    pools = _gasha_active_pools(state.now())
    pool = None
    for p in pools:
        if str(p.get("id")) == gid:
            pool = p
            break
    if pool is None:
        base = _gasha_resp_row({})
        base.update({"gasha_id": _arg_int(gid, 0), "sangvis_gasha_info": {},
                     "sangvis_gasha_list": [], "last_refresh_time": 0,
                     "refresh_left": 0})
        return base
    now = state.now()
    # 冷却判定先做在写盘之外：冷却内原样返回，连 L1 都不碰。
    d0 = l1()
    rec0 = (d0.get(SANGVIS_GASHA_KEY) or {}).get(gid)
    if isinstance(rec0, dict):
        try:
            refresh0 = int(pool.get("refresh") or 0)
            last0 = int(rec0.get("last_refresh_time") or 0)
        except (TypeError, ValueError):
            refresh0, last0 = 0, 0
        if (rec0.get("refreshed") and refresh0 > 0
                and now - last0 < refresh0):
            row0 = _gasha_row(d0, pool, rec0, rmap)
            base = _gasha_resp_row(row0)
            base.update({"sangvis_gasha_info": row0,
                         "sangvis_gasha_list": [row0],
                         "last_refresh_time": int(last0),
                         "refresh_left": _gasha_refresh_left(pool, rec0, now)})
            return base

    def apply(d):
        st = _gasha_state(d, pools, rmap)
        rec = st.get(gid)
        if rec is None:
            return {"why": "no-pool", "row": {}, "refresh_left": 0}
        try:
            refresh = int(pool.get("refresh") or 0)
            last = int(rec.get("last_refresh_time") or 0)
        except (TypeError, ValueError):
            refresh, last = 0, 0
        first = not rec.get("refreshed")
        if not first and refresh > 0 and now - last < refresh:
            return {"why": "cooldown:%d<%d" % (now - last, refresh),
                    "row": _gasha_row(d, pool, rec, rmap),
                    "refresh_left": _gasha_refresh_left(pool, rec, now)}
        if refresh_type == 1:
            _gasha_full_reset(d, rec, pool, rmap, now)
        else:
            # 刷新 exclude 当前三格：尽量 3 个都与当前不同（计划 5 §2.4）。
            rec["area"] = _gasha_roll_area(
                rec["content"], rmap, _sangvis_collected_ids(d),
                _sangvis_owned_ids(d), exclude=set(rec.get("area") or []))
            rec["last_refresh_time"] = int(now)
            rec["refreshed"] = 1
        return {"why": "", "row": _gasha_row(d, pool, rec, rmap),
                "refresh_left": _gasha_refresh_left(pool, rec, now)}

    res = state.mutate(apply, "Sangvis/gashaRefresh gasha=%s type=%d"
                             % (gid, refresh_type))
    if not isinstance(res, dict):
        res = {"why": "err", "row": {}}
    if res.get("why"):
        state.log_note("Sangvis/gashaRefresh gasha=%s type=%d 未刷新：%s"
                       % (gid, refresh_type, res["why"]))
    row = res.get("row") or {}
    # 顶层带池行（gasha_content 等），客户端才会立即重画三格与剩余数量。
    base = _gasha_resp_row(row)
    base.update({"sangvis_gasha_info": row,
                 "sangvis_gasha_list": [row] if row else [],
                 "last_refresh_time": int(row.get("last_refresh_time") or 0),
                 "refresh_left": int(res.get("refresh_left") or 0)})
    return base


@handler("Sangvis/gashaReset")
def sangvis_gasha_reset(uid, req):
    """捕获池重置（客户端 RequestSangvisResetGasha；请求体可能没有字段）。

    can_reset=="1"（抽到 BOSS 后置位）**或池内 BOSS 已捕获**（图鉴
    sangvis_capture_collect_info 已含该 BOSS 的图鉴 id）时做完整重置；否则
    原样返回。请求带 gasha_id 时只重置该池，不带时重置所有满足条件的当前
    有效池。完整重置会按 2.2 资格过滤重建三格。
    """
    gid = str(req.get("gasha_id") or "")
    rmap = sangvis_reward_map()
    pools = _gasha_active_pools(state.now())
    now = state.now()
    # 没有需要重置的池时原样返回，不写盘。
    d0 = l1()
    st0 = d0.get(SANGVIS_GASHA_KEY) or {}
    coll0 = _sangvis_collected_ids(d0)

    def need_reset(rec, p):
        return (str(((rec or {}).get("can_reset")) or "0") == "1"
                or _gasha_boss_captured(p, rec or {}, rmap, coll0))

    can_any = any(
        (not gid or str(p.get("id")) == gid)
        and need_reset(st0.get(str(p.get("id"))) or {}, p)
        for p in pools)
    if not can_any:
        rows0 = [_gasha_row(d0, p, st0.get(str(p.get("id"))) or {}, rmap)
                 for p in pools
                 if not gid or str(p.get("id")) == gid]
        first0 = rows0[0] if rows0 else {}
        base = _gasha_resp_row(first0)
        if not base.get("gasha_id") and gid:
            base["gasha_id"] = _arg_int(gid, 0)
        base.update({"sangvis_gasha_info": first0,
                     "sangvis_gasha_list": rows0})
        return base

    def apply(d):
        st = _gasha_state(d, pools, rmap)
        coll = _sangvis_collected_ids(d)
        rows = []
        for p in pools:
            pid = str(p.get("id"))
            if gid and pid != gid:
                continue
            rec = st.get(pid)
            if rec is None:
                continue
            if (str(rec.get("can_reset") or "0") == "1"
                    or _gasha_boss_captured(p, rec, rmap, coll)):
                _gasha_full_reset(d, rec, p, rmap, now)
            rows.append(_gasha_row(d, p, rec, rmap))
        return rows

    rows = state.mutate(apply, "Sangvis/gashaReset gasha=%s" % (gid or "*"))
    if not isinstance(rows, list):
        rows = []
    state.log_note("Sangvis/gashaReset gasha=%s -> %s"
                   % (gid or "*",
                      json.dumps([{"gasha_id": r.get("gasha_id"),
                                   "can_reset": r.get("can_reset")}
                                  for r in rows], ensure_ascii=False)))
    first = rows[0] if rows else {}
    # 顶层也带池行：成功回调按顶层 gasha_id 定位后 SetDynamicData 重画，
    # 只放 sangvis_gasha_info 时客户端要重进捕获屏才刷新（实机 0/100）。
    base = _gasha_resp_row(first)
    if not base.get("gasha_id") and gid:
        base["gasha_id"] = _arg_int(gid, 0)
    base.update({"sangvis_gasha_info": first,
                 "sangvis_gasha_list": rows})
    return base


# ================================================================ Commander 族 7 条（2026-11-19）
#
# 与上三段（「路由覆盖补齐」「Gun 族 12 条补齐」「Dorm 族 11 条补齐」）同理：
# 集中追加在文件末尾，避免与并行工作流在文件上部的编辑冲突。
#
# 信封判据（同前段，来自运行时 dump 反汇编的规律）：
#   SuccessHandleData      → WWW::get_text → ConnectionController::CheckONE
#                            （只认明文 "[]"/"1"）→ handler 必须 return []
#                            且路由名进 gfserver.PLAIN_ACK_ROUTES
#   SuccessJsonHandleData  → JsonWWWResultHandler → '#'+gzip 加密 JSON 信封
# 本段 7 条里 6 条是 SuccessHandleData（明文 ack），只有 getColor 是 JSON。
#
# 证据来源（各 handler docstring 逐条引用）：
#   tools/_simrecon_requrls_map.out:369-374 / :435 —— 7 条路由字符串
#   本 ask 附带的 meta/VA：类 RequestCommanderGender(95550-95552) /
#   RequestSetCommanderEmoji(95553-95555) / RequestSaveCommanderDressed
#   (95556-95558) / RequestSaveCommanderPreset(95559-95561) /
#   RequestUseCommanderPreset(95562-95564) / RequestUseColorant(95565-95567) /
#   RequestUnLockCommanderEffect(95768-95770)，以及 dis_one.py 对 95563/95566/
#   95567 的反汇编窗口。
#
# L1 落点（本档 .tmp/dev/l1.json 实测，11 键）：
#   commander_with_user_info = {user_id, commander_emoji, commander_title,
#   dressed, preset1..preset4, fail_num, is_init_effect, gender}（全字符串）；
#   commander_uniform_info = [{user_id, commander_uniform_id, color_get:[int],
#   get_color_num:"str", create_time}]（33 行，行结构同 handlers.py:4946-4952
#   的 _grant_package 制服分支，建行代码在 5034-5036；行号 2026-11-20 校正，
#   原引用 4718-4722 因文件上部并行插入已漂移）。
#   读取口径：_self_commander_info（handlers.py:28227）把 cw 的
#   commander_emoji/commander_title/dressed/preset1..4 补进 commander_info。
#
# 注意：本段**不**修改 gfserver.py；明文 ack 路由由脚本统一接进
# PLAIN_ACK_ROUTES（见本批 ImplResult.plainAcks）。
COMMANDER_INFO_KEY = "commander_with_user_info"
COMMANDER_UNIFORM_KEY = "commander_uniform_info"
COMMANDER_PRESET_SLOTS = (1, 2, 3, 4)


def _commander_info_row(d):
    """L1 的 commander_with_user_info 单行（dict；缺失/类型不对则建新行）。

    官方 L1 与 samples.json Index/index 里它都是**单行对象**而不是数组
    （tools/savepack/official_baseline.json 的 Index/index 响应同名键 11 键
    全空串），_self_commander_info（handlers.py:28227-28235，按 dict 读 cw
    后把键补进 commander_info）也是按 dict 读，
    所以这里统一按 dict 建容器。
    """
    cw = d.get(COMMANDER_INFO_KEY)
    if not isinstance(cw, dict):
        cw = d[COMMANDER_INFO_KEY] = {}
    return cw


def _commander_uniform_row(d, uniform_id):
    """按 commander_uniform_id 找 commander_uniform_info 行（找不到回 None）。

    表是**行数组**（handlers.py:4946-4952 _grant_package 制服分支的建行口径、
    本档 33 行实测；原引用 4713-4722 因并行插入已漂移，2026-11-20 校正），
    元素键 user_id/commander_uniform_id/color_get/get_color_num/create_time。
    uniform_id 用字符串比较（实测行里是字符串 "1010"/"2820"）。
    """
    key = str(uniform_id or "")
    if not key:
        return None
    for row in d.get(COMMANDER_UNIFORM_KEY) or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("commander_uniform_id")) == key:
            return row
    return None


@handler("Commander/changeGender")
def commander_change_gender(uid, req):
    """改指挥官性别。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:369
        `static+0xb90 'Commander/changeGender'`；
      · 请求键 `gender`：类 RequestCommanderGender（meta 95550-95552，
        findmethod.py midx=109384/109385/109386）；keyscan.py 95551 打出
        `ldr x1,[x8] ; 'gender'` + JsonData/get_Item KEY 'gender'；
      · 信封：方法名以 SuccessHandleData 结尾 ⇒ WWW::get_text → CheckONE
        （只认 "[]"），必须 return [] 且登记 PLAIN_ACK_ROUTES。
    响应键：无（明文 ack 无响应体）。
    落账：L1 commander_with_user_info.gender（本档实测 'gender':'1'），并镜像
    user_info.gender —— 两者实测同值，且 _self_friend_record 就是按
    `fi.gender or ui.gender` 读（handlers.py:28289；原引用 27954 已漂移，
    2026-11-20 校正）。值域按实测只认 0/1，
    其它值不落库（不猜官方枚举）。
    """
    _ensure_plain_ack("Commander/changeGender")
    gender = _fi_int(req.get("gender"), -1)
    if gender not in (0, 1):
        state.log_note("Commander/changeGender 值 %r 不在实测值域 0/1，不落库"
                       % (req.get("gender"),))
        return []

    def apply(d):
        _commander_info_row(d)["gender"] = str(gender)
        state.ui(d)["gender"] = str(gender)
        return gender

    state.mutate(apply, "Commander/changeGender gender=%d" % gender)
    return []


@handler("Commander/changeEmoji")
def commander_change_emoji(uid, req):
    """改指挥官表情。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:370
        `static+0xb98 'Commander/changeEmoji'`；
      · 请求键 `emoji_id`：类 RequestSetCommanderEmoji（meta 95553-95555），
        keyscan.py 95554 打出 'emoji_id' + JsonData/get_Item KEY 'emoji_id'；
        clsfields.py --exact RequestSetCommanderEmoji 字段 `F: emoji`
        （**字段名 emoji ≠ JSON 键 emoji_id**，按 keyscan 的键名走）；
      · 信封：SuccessHandleData ⇒ 明文 ack。
    响应键：无。
    落账：L1 commander_with_user_info.commander_emoji（本档实测 '11'，另一
    存档实测 '2'；_self_commander_info 在 handlers.py:28234 把它补进
    commander_info，原引用 27899 已漂移，2026-11-20 校正）。emoji_id 取 int（客户端字段是 int，见 keyscan 的
    get_Item + Write(int) 口径），负数不落库。
    """
    _ensure_plain_ack("Commander/changeEmoji")
    emoji = _fi_int(req.get("emoji_id"), -1)
    if emoji < 0:
        state.log_note("Commander/changeEmoji emoji_id=%r 无法解析，不落库"
                       % (req.get("emoji_id"),))
        return []

    def apply(d):
        _commander_info_row(d)["commander_emoji"] = str(emoji)
        return emoji

    state.mutate(apply, "Commander/changeEmoji emoji=%d" % emoji)
    return []


@handler("Commander/changeDressed")
def commander_change_dressed(uid, req):
    """实机 dressed_info 包含五个装备槽及尾标。只保存已拥有的服装。"""
    _ensure_plain_ack("Commander/changeDressed")
    value=req.get("dressed_info")
    if not isinstance(value,str) or len(value)>128:
        return []
    parts=value.split(",")
    if len(parts)!=6 or not parts[-1].isdecimal():
        return []
    slots={str(r[0]):int(r[5]) for r in _stc_zip_rows("5083")}
    def apply(d):
        for slot,part in enumerate(parts[:5],1):
            if part in ("","0","0:",":"):
                continue
            key,sep,color=part.partition(":")
            if slots.get(key)!=slot or not sep:
                return False
            owned=_commander_uniform_row(d,key)
            if not owned:
                return False
            if color and color not in {str(c) for c in owned.get("color_get") or []}:
                return False
        _commander_info_row(d)["dressed"]=value
        return True
    if not state.mutate(apply,"Commander/changeDressed"):
        state.log_note("Commander/changeDressed rejected: "+repr(value))
    return []


@handler("Commander/savePreset")
def commander_save_preset(uid, req):
    """保存指挥官装扮预设。**信封 = 明文 ack（响应必须是 "[]"）**。

    ⚠ 契约未实证，实机验证后再定形（本批 confidence=low）：
      · 路由：tools/_simrecon_requrls_map.out:372
        `static+0xba8 'Commander/savePreset'`；
      · 类 RequestSaveCommanderPreset（meta 95559-95561），clsfields.py
        --exact 字段 `F: preset, index`；调用点
        CommanderPresetListController::SaveCommanderPresetRequest
        （meta 53659 va=0x3cc4a4c）反汇编可见 new RequestSaveCommanderPreset
        后 b 到 0x2732d94 发送；SuccessHandleData ⇒ 明文 ack 已定案；
      · **请求键名未取证**：Request 方法体（meta 95560 va=0x282fc5c）同样是
        密文（dis_one / keyscan / lit_slot --scan 均无指令输出）。
    请求键：无（契约 requiredKeys=[]）。
    响应键：无。
    落账：**不落库**。落库点是 L1 commander_with_user_info.preset1..preset4
    （_self_commander_info 在 handlers.py:28235 读，原引用 27900 已漂移
    2026-11-20 校正，本档实测 preset1=
    '1112:,1120:,1132:,1140:,1152:,0'，preset2-4 空串）。虽然字段名
    preset/index 提示「槽位 + 串」，但 JSON 键名未知、槽位编号口径未知
    （1 起还是 0 起），按 Gun/preset（handlers.py:34376，覆盖同号旧行；原
    引用 34041 已漂移，2026-11-20 校正）的
    写法照抄会把预设写进错误槽 —— 等键名实证后再补。
    """
    _ensure_plain_ack("Commander/savePreset")
    state.log_note("Commander/savePreset 收到请求（键名未取证，本实现只回 ack）"
                   " req=%r" % (str(req)[:200],))
    return []


@handler("Commander/usePreset")
def commander_use_preset(uid, req):
    """应用指挥官装扮预设。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:373
        `static+0xbb0 'Commander/usePreset'`；
      · 请求键 `pos`：类 RequestUseCommanderPreset（meta 95562-95564），
        dis_one.py 95563 完整反汇编：0x2375494 adrp+ldr 取槽
        0x7af8000+0x3d0 = 'pos' → 0x23754a8 JsonWriter::WritePropertyName →
        0x23754ac 读 [x19+0x38] (int) → 0x23754cc JsonWriter::Write →
        0x23754e8 WriteObjectEnd ⇒ 请求体 {"pos":<int>}；keyscan.py 95563 亦
        打出 KEY 'pos'。**字段名是 index 但 JSON 键是 pos**，不按字段名猜；
      · 信封：SuccessHandleData ⇒ 明文 ack。
    响应键：无。
    落账：把 presetN（N=pos，1..4）搬到 commander_with_user_info.dressed。
    ⚠ 这段「搬哪个字段」是**形状推断**：dressed 与 presetN 在本档实测同为
    逗号分隔的 'uniformId:colorId' 串（dressed '1112:,2920:1,1131:,3640:2,
    1151:,0' vs preset1 '1112:,1120:,1132:,1140:,1152:,0'），且预设的语义
    就是「存/取装扮」，故应用预设 = 用预设串覆盖 dressed；pos 不在 1..4 或
    该槽为空串时不动 L1（不写空串把玩家装扮清空）。
    """
    _ensure_plain_ack("Commander/usePreset")
    pos = _fi_int(req.get("pos"), 0)
    if pos not in COMMANDER_PRESET_SLOTS:
        state.log_note("Commander/usePreset pos=%r 不在 1..4，不落库"
                       % (req.get("pos"),))
        return []

    def apply(d):
        cw = _commander_info_row(d)
        src = str(cw.get("preset%d" % pos) or "")
        if not src:
            return None                      # 空槽：不动 dressed
        cw["dressed"] = src
        return pos

    used = state.mutate(apply, "Commander/usePreset pos=%d" % pos)
    if used is None:
        state.log_note("Commander/usePreset pos=%d 预设槽为空，保持 dressed 不变"
                       % pos)
    return []


@handler("Commander/getColor")
def commander_get_color(uid, req):
    """取用/解锁指挥官制服染色。**信封 = 标准 JSON**（'#'+gzip）。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:374
        `static+0xbb8 'Commander/getColor'`；
      · 类 RequestUseColorant（meta 95565-95567），clsfields.py --exact 字段
        `F: uniformID, type, color, jsonData`；方法名以 SuccessJsonHandleData
        结尾 ⇒ 标准 #+gzip JSON 信封；
      · 请求键：dis_one.py 95566 三次 JsonWriter::WritePropertyName，槽值分别
        'uniform_id'(0x237502c) / 'type'(0x2375078) / 'color'(0x23750d0)
        ⇒ {"uniform_id":…, "type":…, "color":…}（uniform_id 是字符串，实测
        制服行 commander_uniform_id 为 "1010" 这类串）；
      · 响应键 `color`（requiredKeys）：dis_one.py 95567 在 0x2375254 对参数
        x1（响应 JsonData）调 JsonData::Contains('color')，命中分支取
        [x19+0x3c] 比较 —— 客户端**无条件读 'color'**，缺键会 KeyNotFound。
    响应：{"color": <int>}，值 = 请求里的 color 回显（客户端只拿它做比对，
    服务端无其它颜色状态可回，不编造颜色 id）。
    落账：把 color 去重追加进该制服行的 color_get（int 数组，本档实测
    [2,4,1] / [0,2]），行结构同 handlers.py:4946-4952（原引用 4718-4722 已
    漂移，2026-11-20 校正）。
    **不动 get_color_num**：实测它与 color_get 长度不相等（2820 行
    color_get=[0,2] 而 get_color_num="0"；2920 行 [2,4,1] 而 "2"），语义
    （染色剂余量？已用次数？）未取证，按契约不编造字段值。
    type 的语义（解锁/使用）未实证：本实现只做颜色集合去重追加，不按 type
    分支，也不扣道具（染色剂 id 未知，宁可不扣也不错扣）。
    """
    uniform_id = str(req.get("uniform_id") or "")
    color = _fi_int(req.get("color"), -1)
    if color < 0:
        state.log_note("Commander/getColor color=%r 无法解析，按 0 回显"
                       % (req.get("color"),))
        color = 0

    def apply(d):
        row = _commander_uniform_row(d, uniform_id)
        if row is None:
            return None
        got = row.get("color_get")
        if not isinstance(got, list):
            got = row["color_get"] = []
        if color not in got:
            got.append(color)
        return len(got)

    n = state.mutate(apply, "Commander/getColor uniform=%s type=%r color=%d"
                           % (uniform_id, req.get("type"), color))
    if n is None:
        state.log_note("Commander/getColor uniform=%s 不在 commander_uniform_info"
                       "（只回 color，不落库）" % uniform_id)
    return {"color": color}


@handler("Commander/unClockEffect")
def commander_unclock_effect(uid, req):
    """解锁指挥官特效。**信封 = 明文 ack（响应必须是 "[]"）**。

    证据来源：
      · 路由：tools/_simrecon_requrls_map.out:435
        `static+0xda0 'Commander/unClockEffect'`；
      · 类 RequestUnLockCommanderEffect（meta 95768-95770），clsfields.py
        --exact 字段 `F: effectId`；keyscan.py 95769 打出
        `ldr x1,[x8] ; 'effect_item_id'` + JsonData/get_Item KEY
        'effect_item_id'（**JSON 键 effect_item_id ≠ 字段名 effectId**）；
        SuccessHandleData ⇒ 明文 ack；
      · 写法参照 Gun/offSpecialEffect（handlers.py:3047）：单字段写 + 明文 []。
    响应键：无。
    落账：L1 commander_with_user_info.is_init_effect（本档实测 '1'）。
    L1 里没有「已解锁特效列表」这类容器（本轮实跑 l1 无 effect* 键），
    effect_item_id 无从落账，故只置 is_init_effect="1"（唯一实测值），并把
    effect_item_id 写日志留档 —— 不凭空造特效集合。
    """
    _ensure_plain_ack("Commander/unClockEffect")
    eff = str(req.get("effect_item_id") or "")

    def apply(d):
        _commander_info_row(d)["is_init_effect"] = "1"
        return "1"

    state.mutate(apply, "Commander/unClockEffect effect_item_id=%s" % eff)
    state.log_note("Commander/unClockEffect effect_item_id=%s -> is_init_effect=1"
                   % eff)
    return []


def _new_component_row(d, component_id):
    """新重装组件行（schema 照抄 L1 vehicle_component_with_user_info 样本）。"""
    rows = d.setdefault("vehicle_component_with_user_info", {})
    if not isinstance(rows, dict):
        rows = d["vehicle_component_with_user_info"] = {}
    best = 12000000
    for k in rows:
        try:
            best = max(best, int(k))
        except (TypeError, ValueError):
            pass
    row = {
        "id": str(best + 1), "user_id": str(state.ui(d).get("id") or ""),
        "component_id": str(component_id), "exp": "0", "level": "0",
        "skin": "0", "is_locked": "0",
        "roll_1": "", "roll_2": "", "roll_3": "", "roll_4": "", "roll_5": "",
        "unlocked_att": "", "heavy_damage": "0", "light_damage": "0",
        "reload": "0", "precision": "0", "hit": "0", "armor": "0",
        "dodge": "0", "crit_rate": "0", "crit_damage": "0",
        "L_armor_piercing": "0", "def_break": "0", "H_armor_piercing": "0",
        "atk_speed": "0", "energy": "0", "energy_bak": "0", "skill": "",
    }
    rows[row["id"]] = row
    return row


# ======================================================================
# 灰域探查（Daily / StcDaily_*）接口层
#
# 契约：docs/DAILY_CONTRACT.md §9（端点表）、§1/§2/§5（响应键）。
# 数据层：server/daily_data.py（表读取/纯规则/L1 状态，全部写走 state.mutate）。
#
# 开关：GF_DAILY=1 才启用；未设置时每个入口回**键完整、类型正确**的降级壳，
#       客户端 get_Count/get_Int 不会抛（先例：Mission/eventDraw 回空数组）。
# 说明：
#   - Daily/index、Daily/resetMap、Daily/eventOption 的响应键严格按契约；
#     `daily_pt_item` 恰好一个键（客户端只取第一个 key 当积分道具 id）。
#   - test/mapRouteSetCheck 的成功回调只把 response 交给 Lua delegate
#     （0x27EDDBC → XLua.DelegateBridge::__Gen_Delegate_Imp850，本次反汇编），
#     不解析键、也不走 CheckONE，所以走普通 JSON 信封即可。
# ======================================================================

_DAILY_EVENT_SHELL = {
    "daily_pt_item": {},
    "daily_status_with_user_info": {},
    "daily_mail_list": [],
    "daily_perfect_prize": 0,
}


def _daily_int(req, key, default=0):
    """请求字段转 int（缺键/坏值回 default）。"""
    try:
        v = req.get(key) if isinstance(req, dict) else default
        if v is None or v == "":
            return int(default)
        return int(v)
    except (TypeError, ValueError, AttributeError):
        return int(default)


def _daily_err(what, exc):
    print("!! %s failed: %r（回降级壳）" % (what, exc), file=sys.stderr)


def _daily_index_response():
    """Daily/index、Daily/resetMap 共用响应（契约 §9：与 RefreshAllData 同构）。"""
    if not daily_data.enabled():
        return daily_data.index_shell()
    try:
        payload = daily_data.ensure_state()
    except Exception as exc:                      # noqa: BLE001
        _daily_err("Daily/index", exc)
        return daily_data.index_shell()
    if not isinstance(payload, dict):
        return daily_data.index_shell()
    payload.pop("ok", None)
    return payload


@handler("Daily/index")
def daily_index(uid, req):
    """灰域探查首页 / 地图刷新（RequestGetDailyExploreHexMap::Success）。"""
    return _daily_index_response()


@handler("Daily/resetMap")
def daily_reset_map(uid, req):
    """重开本难度 run（RequestDailyExploreResetMap）。

    请求 {"difficulty": 1..4}；响应与 index 同构（客户端 Clear() 后
    RefreshAllData）。GF_DAILY 关闭/5209 未就绪时回空壳，客户端保持可解析。
    """
    if not daily_data.enabled():
        return daily_data.index_shell()
    difficulty = _daily_int(req, "difficulty", 0)
    try:
        payload = daily_data.reset_map(difficulty or None)
    except Exception as exc:                      # noqa: BLE001
        _daily_err("Daily/resetMap", exc)
        return daily_data.index_shell()
    if not isinstance(payload, dict) \
            or "daily_status_with_user_info" not in payload:
        return daily_data.index_shell()
    payload.pop("ok", None)
    return payload


@handler("test/dailyMapRouteList")
def daily_map_route_list(uid, req):
    """地图路线列表（RequestDailyExploreMapRouteList）。

    {"map_route_list": {"<map_id>": {map_id,is_check,route,route2}}}；
    route 取 5230 官方串，route2 由 daily_data 生成的第二条合法邻接链。
    """
    try:
        return daily_data.route_list_payload()
    except Exception as exc:                      # noqa: BLE001
        _daily_err("test/dailyMapRouteList", exc)
        return {"map_route_list": {}}


@handler("test/mapRouteSetCheck")
def daily_map_route_set_check(uid, req):
    """保存路线检查状态（RequestDailyExploreMapRouteSetCheck）。

    请求 {"map_id": int, "is_check": 0/1}；成功回调交 Lua delegate、不解析键。
    """
    if not daily_data.enabled():
        return {"ok": 0, "disabled": 1}
    map_id = _daily_int(req, "map_id", 0)
    is_check = _daily_int(req, "is_check", 0)
    if map_id <= 0:
        return {"ok": 0, "reason": "bad map_id"}
    try:
        return daily_data.set_route_check(map_id, 1 if is_check else 0)
    except Exception as exc:                      # noqa: BLE001
        _daily_err("test/mapRouteSetCheck", exc)
        return {"ok": 0}


@handler("Daily/eventOption")
def daily_event_option(uid, req):
    """选择事件选项（RequestGetDailyEventOption）。

    请求 {"spot_id": int, "option_id": int}；响应只需要
    daily_pt_item / daily_status_with_user_info / daily_mail_list /
    daily_perfect_prize（RefreshMapStatus 只读这四个；契约 §5.1）。
    """
    if not daily_data.enabled():
        return dict(_DAILY_EVENT_SHELL)
    spot_id = _daily_int(req, "spot_id", 0)
    option_id = _daily_int(req, "option_id", 0)
    if spot_id <= 0 or option_id <= 0:
        return dict(_DAILY_EVENT_SHELL)
    try:
        daily_data.ensure_state()                 # 无状态时先建档
        payload = daily_data.apply_event_option(spot_id, option_id)
    except Exception as exc:                      # noqa: BLE001
        _daily_err("Daily/eventOption", exc)
        return dict(_DAILY_EVENT_SHELL)
    if not isinstance(payload, dict) or not payload.get("ok"):
        # 选项不合法/状态未建档：不刷客户端状态，回同形空壳
        return dict(_DAILY_EVENT_SHELL)
    return {key: payload.get(key, _DAILY_EVENT_SHELL[key])
            for key in _DAILY_EVENT_SHELL}


def _daily_grant_prize(d, prize_id):
    """灰域积分奖励（5079 prize id，150001 首轮 / 150031 普通轮）。"""
    return _grant_prize(d, int(prize_id))


def _daily_grant_gun(d, gun_id):
    """首通人形入账（与 _grant_prize 的枪分支同口径：建行 + 图鉴收集）。"""
    gid = int(gun_id)
    row = _new_gun_row(d, gid)
    d.setdefault("gun_with_user_info", []).append(row)
    _gun_collect_add(d, gid)
    return int(row["id"])


def _daily_grant_component(d, component_id):
    """难度 4 装甲组件入账（vehicle_component_with_user_info）。"""
    row = _new_component_row(d, int(component_id))
    # 任务进度：5188 identity=5「获取6个机动装甲组件」
    # （type=get_vehicle_component, count=6，官方文案）；灰域探查难度 4 组件
    # 在 apply_battle_result 的 state.mutate 内经由本回调落账，失败不走到这里。
    _quest_tick(d, "get_vehicle_component")
    return int(row["id"])


def _daily_grant_drop(d, drop):
    """把 mission_drop 的 gun/v_component 落 L1，返回实例 id 供响应回显。"""
    got = {"gun": [], "component": []}
    for gid in (drop or {}).get("gun") or {}:
        try:
            iid = _daily_grant_gun(d, int(gid))
        except (TypeError, ValueError):
            continue
        got["gun"].append({"gun_id": int(gid), "gun_with_user_id": iid,
                           "number": 1})
    for cid in list(((drop or {}).get("component") or {}).keys()) \
            + list(((drop or {}).get("v_component") or {}).keys()):
        try:
            iid = _daily_grant_component(d, int(cid))
        except (TypeError, ValueError):
            continue
        got["component"].append({"component_id": int(cid),
                                 "component_with_user_id": iid,
                                 "number": 1})
    return got


def _daily_info(charge):
    """startMission 的 daily_info；非灰域战斗回 {}。

    形状（DAILY_CONTRACT §3.2）：
      ticket_info.item_list = {"10702": "-6"}（字符串增量，负=消耗）
      ticket_info.rs        = {"mp": -60, "ammo": -60, "mre": -60, "part": -60}
      fight_environment_skill_info = [{"<optionId>": "<delay>"}, ...]
    """
    if not charge:
        return {}
    info = charge.get("ticket_info") or {}
    rs_in = info.get("rs") or {}
    rs = {k: int(rs_in.get(k) or 0) for k in state.WALLET_KEYS}
    items = {str(k): str(v)
             for k, v in (info.get("item_list") or {}).items()}
    entries = daily_data.parse_fight_environment_skill(
        charge.get("fight_environment_skill") or "")
    return {"ticket_info": {"item_list": items, "rs": rs},
            "fight_environment_skill_info": [{str(e[0]): str(e[4])}
                                             for e in entries]}


def _daily_sync_keys():
    """startMission/battleFinish/simu 响应里附带的灰域状态（客户端 Contains
    保护，供 GameData::ReadUserInfo → MissionAction::ReadDailyExploreData）。"""
    payload = daily_data.index_payload()
    return {"daily_status_with_user_info":
            payload.get("daily_status_with_user_info") or {},
            "daily_pt_item": payload.get("daily_pt_item") or {}}


def _daily_finish_plan_now(now=None):
    """Daily/finishPlan：逐场已结算的直接汇总；跳过的按等级模拟。

    - 已有 battle 记录的 spot 不重复打（apply_battle_result 幂等）；
    - 未打的 spot 用 5212 难度推荐等级 vs L1 队伍最高等级判胜负，
      胜才结算、遇败停止（PLAN_9 §3.5）；
    - 返回 mission_drop = 本 plan 全部已结算战斗的掉落合并。
    """
    now = int(now if now is not None else state.now())
    st = daily_data.read_state()
    status = st["daily_status_with_user_info"]
    cyc = st["daily_cycle"]
    plan_ids = [int(x) for x in (cyc.get("plan_ids") or [])]
    settled = []
    stopped = ""
    if plan_ids and status:
        by_id = {int(s["spot_id"]): s
                 for s in st["daily_map_with_user_info"]}
        battles = daily_data.plan_battles(cyc, plan_ids)
        difficulty = int(status.get("difficulty") or 1)
        stype = int(status.get("state_type") or 1)
        snapshot = state.load()
        for sid in plan_ids:
            if sid in battles:
                continue
            spot = by_id.get(sid)
            if not spot:
                stopped = "spot %d 不在当前地图" % sid
                break
            mission = daily_data.spot_mission(spot, stype)
            if not mission:
                # 事件点没有战斗 mission：计划模式自动选第一个选项并标记完成
                opts = daily_data._split_ints(spot.get("event_options"))
                if int(spot.get("spot_type") or 0) == 4 and opts:
                    ev_res = daily_data.apply_event_option(
                        sid, opts[0], now)
                    if not ev_res.get("ok"):
                        stopped = ev_res.get("reason") or "事件点结算失败"
                        break
                    settled.append(sid)
                    continue
                stopped = "spot %d 没有当前昼夜的 mission" % sid
                break
            if not daily_data.simulate_win(snapshot, difficulty, mission):
                stopped = "模拟战斗失败 spot=%d" % sid
                break
            res = daily_data.apply_battle_result(
                True, sid, mission, now, grant_prize=_daily_grant_prize,
                grant_gun=_daily_grant_gun,
                grant_component=_daily_grant_component)
            if not res.get("ok"):
                stopped = res.get("reason") or "结算失败"
                break
            settled.append(sid)
    st = daily_data.read_state()
    agg = daily_data.plan_drop_summary(st["daily_cycle"], plan_ids)
    battles = daily_data.plan_battles(st["daily_cycle"], plan_ids)
    pt = sum(int(rec.get("pt_added") or 0)
             for recs in battles.values() for rec in recs)
    out = {"mission_drop": agg, "pt_added": pt,
           "settled_spots": settled, "plan_ids": plan_ids}
    if stopped:
        out["stopped"] = stopped
    out.update(_daily_sync_keys())
    return out


@handler("Daily/startPlan")
def daily_start_plan(uid, req):
    """开始计划模式（RequestDailyStartPlan）。

    plan = "score,onlyuseticket|id,id,..."（DAILY_CONTRACT §4.1）。
    客户端不解析响应键，只走 delegate；这里回 ack + 本次扣费明细。
    """
    if not daily_data.enabled():
        return {"ok": False, "disabled": 1}
    plan = str(req.get("plan") or "")
    try:
        daily_data.ensure_state()
        res = daily_data.start_plan(plan)
    except Exception as exc:                      # noqa: BLE001
        _daily_err("Daily/startPlan", exc)
        return {"ok": False, "reason": "startPlan 异常"}
    if not isinstance(res, dict):
        return {"ok": False, "reason": "startPlan 无结果"}
    res.pop("status", None)
    return res


@handler("Daily/finishPlan")
def daily_finish_plan(uid, req):
    """计划结算（RequestDailyFinishPlan）。

    mission_drop 必须是**JSON 字符串**：客户端
    RequestDailyFinishPlan::SuccessJsonHandleData(0x27EE31C) 取
    `json["mission_drop"]` 后走虚方法 ToString() → String.Replace("\\","")
    → JsonMapper.ToObject。LitJson 的 JsonData 对 object 调 ToString()
    得到的是类型名 "JsonData" → "Invalid character 'J'"（2026-10-28
    18:05 实机 crashlog，finishPlan 后必现）。传字符串时 ToString()
    返回其内容，正好被 ToObject 解析成 §4.3 的 4 键对象。
    """
    empty = json.dumps(daily_data.empty_drop(), ensure_ascii=False,
                       separators=(",", ":"))
    if not daily_data.enabled():
        return {"mission_drop": empty}
    try:
        daily_data.ensure_state()
        out = _daily_finish_plan_now()
    except Exception as exc:                      # noqa: BLE001
        _daily_err("Daily/finishPlan", exc)
        return {"mission_drop": empty}
    drop = out.get("mission_drop") or daily_data.empty_drop()
    out["mission_drop"] = json.dumps(drop, ensure_ascii=False,
                                     separators=(",", ":"))
    return out


@handler("Daily/getExmissionLog")
def daily_get_exmission_log(uid, req):
    """装甲突击通关记录（RequestDailyExMissionLog；客户端不解析键）。"""
    mid = _daily_int(req, "mission_id", 0)
    return daily_data.get_exmission_log(mid)


@handler("Mission/simu")
def daily_mission_simu(uid, req):
    """灰域扫荡（RequestDailyExMissionMop）。

    服务端校验本周期已通关 + ex_ticket>0 后扣 1，返回与战斗结算同形的
    reward_* 键（DAILY_CONTRACT §6）+ 实际入账的实例 id。
    """
    empty = {"mission_drop": daily_data.empty_drop(), "reward_gun": [],
             "reward_component": [], "reward_equip": [],
             "reward_prize": [], "reward_item": []}
    if not daily_data.enabled():
        return empty
    mid = _daily_int(req, "mission_id", 0)
    try:
        daily_data.ensure_state()
        res = daily_data.simu(mid)
    except Exception as exc:                      # noqa: BLE001
        _daily_err("Mission/simu", exc)
        return empty
    if not res.get("ok"):
        out = dict(empty)
        out.update(_daily_sync_keys())
        out["reason"] = res.get("reason")
        return out
    drop = res.get("drop") or daily_data.empty_drop()
    got = {"gun": [], "component": []}
    if not res.get("replay") and any(drop.values()):
        try:
            got = state.mutate(lambda d: _daily_grant_drop(d, drop),
                               "daily: simu grant mid=%s" % mid)
        except Exception as exc:                  # noqa: BLE001
            _daily_err("Mission/simu grant", exc)
    out = dict(empty)
    out.update({"mission_drop": drop,
                "reward_gun": got["gun"],
                "reward_component": got["component"],
                "replay": bool(res.get("replay"))})
    out.update(_daily_sync_keys())
    return out


