"""M4: L1 player-state layer -- atomic rewrite + change log.

handlers.py reads content/player/l1.json through its own mtime cache; writes
(建造/后勤/抽奖/购买/领奖…) go through here so every mutation is persisted
atomically and every change is logged with a timestamp.

The three paths are fixed literals (this is a single-user local research
server); pathlib is used for the write so no derived path is ever joined.
"""
import calendar
import json
import os
import sys
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
L1_FILE = _HERE / "content" / "player" / "l1.json"
L1_TMP = _HERE / "content" / "player" / "l1.json.tmp"
L1_LOG = _HERE / "content" / "player" / "l1.changes.log"

_lock = threading.RLock()


# ---------------------------------------------------------------- 测试时钟
# GF_CLIENT_NOW（默认关闭）：把服务端「当前时间」整体平移到指定时刻，并继续
# 走秒（客户端 GetCurrentTimeStamp = loginServerTime + 本地已过秒数，冻结值
# 会让客户端越走越超前）。值支持 epoch 秒（如 1795406400）或北京时间串
# "2026-11-23 12:00:00"（与 gfserver version 的 now / handlers._bp_epoch 同
# 口径）。未设置或解析失败时**完全**走真实时间——正式启动不要设置。
# 环境变量在每次取时读取（而不是 import 时缓存），这样同一进程内也能开/关，
# 便于只读验收器断言「默认关闭 / 设置后生效」；默认路径行为不变。
_CLOCK_LOCK = threading.Lock()
_CLOCK = {"raw": None, "fake": None, "real": None}


def _parse_fake_base(raw):
    """GF_CLIENT_NOW → epoch 秒；坏值回 None。"""
    if raw.isdigit():
        return int(raw)
    try:
        # strptime 按 UTC 解，再减 8h → 北京时间串对应的 epoch。
        return calendar.timegm(
            time.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")) - 8 * 3600
    except (ValueError, OverflowError):
        return None


def _clock():
    """返回 (fake_base, real_base)；fake_base=None 表示走真实时间。"""
    raw = (os.environ.get("GF_CLIENT_NOW") or "").strip()
    with _CLOCK_LOCK:
        if raw != _CLOCK["raw"]:
            fake = _parse_fake_base(raw) if raw else None
            if raw and fake is None:
                print("!! GF_CLIENT_NOW 无法解析: %r（按真实时间运行）" % raw,
                      file=sys.stderr)
            _CLOCK["raw"] = raw
            _CLOCK["fake"] = fake
            _CLOCK["real"] = time.time() if fake is not None else None
        return _CLOCK["fake"], _CLOCK["real"]


def now():
    fake, real = _clock()
    if fake is None:
        return int(time.time())
    return int(fake + (time.time() - real))


def load():
    with _lock:
        return json.loads(L1_FILE.read_text(encoding="utf-8"))


def save(d, note=""):
    with _lock:
        L1_TMP.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        L1_TMP.replace(L1_FILE)
        with L1_LOG.open("a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), note))


def mutate(fn, note=""):
    """Apply fn(l1) -> result, persist, return result."""
    with _lock:
        d = load()
        result = fn(d)
        save(d, note)
        return result


def log_note(note):
    """补充一条变更日志（mutate 之后才拿得到结果的场合）。"""
    with _lock:
        with L1_LOG.open("a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), note))


# ------------------------------------------------------------------ helpers

def ui(d):
    return d.setdefault("user_info", {})


def add_res(d, **kv):
    """加减资源（gem/core/coin1..3 都是字符串字段）。只写 user_info——
    四基础资源请用 add_wallet（客户端顶栏钱包锚是 explore_info）。"""
    u = ui(d)
    for k, v in kv.items():
        cur = int(u.get(k) or 0)
        u[k] = str(cur + int(v))


# 四基础资源：客户端顶栏/扣款钱包从 explore_info 重建（GameData::ReadUserInfo
# 末尾 DecodeExploreBalance 覆盖 user_info 初值，2026-10-06 实机对账实证：
# 顶栏显示值 == explore_info，与 user_info 无关）。
WALLET_KEYS = ("mp", "ammo", "mre", "part")


def sync_wallet(d):
    """一次性对齐钱包：以 explore_info 为准写回 user_info（无 explore 键时
    反向补种）。丢弃 user_info 里的历史幽灵入账，避免切换后钱包凭空跳涨。
    幂等；之后所有加减必须走 add_wallet 保持两块一致。"""
    ex = d.setdefault("explore_info", {})
    u = ui(d)
    for k in WALLET_KEYS:
        if ex.get(k) is not None:
            u[k] = str(ex[k])
        elif u.get(k) is not None:
            ex[k] = str(u[k])


def add_wallet(d, **kv):
    """四基础资源（mp/ammo/mre/part）加减，同时写 user_info 与 explore_info；
    其余键（gem/core/coin…）只落 user_info。前提：两块已 sync_wallet 对齐。"""
    u = ui(d)
    ex = d.setdefault("explore_info", {})
    for k, v in kv.items():
        delta = int(v)
        ub = int(u.get(k) or 0)
        u[k] = str(ub + delta)
        if k in WALLET_KEYS:
            eb = int(ex.get(k)) if ex.get(k) is not None else ub
            ex[k] = str(eb + delta)


def add_item(d, item_id, num, *, source="item_ids"):
    """道具增减。进阶卡与协议积分共用调用方的同一次 mutate。"""
    items = d.setdefault("item_with_user_info", [])
    iid = str(item_id)
    for it in items:
        if str(it.get("item_id")) == iid:
            it["number"] = str(int(it.get("number") or 0) + int(num))
            break
    else:
        if num <= 0:
            return None
        it = {"id": str(9000000 + len(items)), "item_id": iid,
              "number": str(num), "last_recover_time": "0"}
        items.append(it)
    if iid == "10606" and source == "item_ids" and int(num) > 0:
        from handlers_impl.shop import _bp_add_pt
        _bp_add_pt(d, int(num))
    return it


def add_skin(d, skin_id):
    """皮肤入账（skin_with_user_info 是 dict，键=skin_id 字符串）。已有则忽略。"""
    skins = d.setdefault("skin_with_user_info", {})
    if not isinstance(skins, dict):
        skins = d["skin_with_user_info"] = {}
    sid = str(skin_id)
    if sid not in skins:
        skins[sid] = {"skin_id": sid, "user_id": str(ui(d).get("id") or ""),
                      "is_read": "0"}
    return skins[sid]


def next_id(d, key):
    """给新行分配一个本地唯一 id（本地移植单机，够用）。"""
    rows = d.get(key) or []
    best = 5000000
    for r in rows:
        try:
            best = max(best, int(r.get("id") or 0))
        except (TypeError, ValueError):
            pass
    return str(best + 1)


def find_slot(d, key, **match):
    for row in d.get(key) or []:
        if all(str(row.get(k)) == str(v) for k, v in match.items()):
            return row
    return None
