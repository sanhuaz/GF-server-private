# -*- coding: utf-8 -*-
"""G-S5 修复自检：送礼好感（Dorm/giftToGun / Dorm/giftToSangvis）加固。

合成 L1（含 gift_with_user_info 行、人形与铁血各一行）写临时文件，
state/handlers 路径指过去，**真**走 state.mutate。

用法: python tools/_m33verify/gs5_check.py
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

SERVER = str(Path(__file__).resolve().parents[2] / "server")
sys.path.insert(0, SERVER)

import state          # noqa: E402
import handlers       # noqa: E402
import gfserver       # noqa: E402

UID = gfserver.account_uid()   # 跟随当前存档 uid（与 gfserver 会话签发一致）

REAL_L1 = Path(SERVER) / "content" / "player" / "l1.json"
before = hashlib.sha256(REAL_L1.read_bytes()).hexdigest()
before_mtime = os.path.getmtime(REAL_L1)

tmp = Path(tempfile.mkdtemp(prefix="gs5_"))
tmp_l1 = tmp / "l1.json"
state.L1_FILE = tmp_l1
state.L1_TMP = tmp / "l1.json.tmp"
state.L1_LOG = tmp / "l1.changes.log"
handlers.L1_FILE = str(tmp_l1)

ok = 0
fail = []


def check(name, cond, extra=""):
    global ok
    if cond:
        ok += 1
        print("  PASS  %s %s" % (name, extra))
    else:
        fail.append(name)
        print("  FAIL  %s %s" % (name, extra))


def setup(gift_number="5", gift_rows=True, gun_favor="1000000",
          gun_topl="2000000"):
    d = {
        "user_info": {"id": UID},
        "gun_with_user_info": [
            {"id": "1001", "gun_id": "1", "favor": gun_favor,
             "favor_toplimit": gun_topl, "soul_bond": "1"},
            {"id": "1002", "gun_id": "2", "favor": "0",
             "favor_toplimit": "1000000"},
        ],
        "sangvis_with_user_info": [
            {"id": "4493", "sangvis_id": "1", "favor": "500000",
             "favor_toplimit": "1000000"},
        ],
        "gift_with_user_info": ([{"id": "1", "item_id": "100003",
                                  "number": gift_number}]
                                if gift_rows else []),
        "item_with_user_info": [],
    }
    tmp_l1.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    handlers._cache.clear()
    return d


def l1_now():
    return json.loads(tmp_l1.read_text(encoding="utf-8"))


def gun(d, gid="1001"):
    return handlers._gun_row_by_id(d, gid)


def gift_num(d):
    for r in d.get("gift_with_user_info") or []:
        if str(r.get("item_id")) == "100003":
            return r.get("number")
    return None


print("== 1. 正常送礼（人形 / 铁血）")
setup("5")
r = handlers.dispatch("Dorm/giftToGun", UID,
                      {"item_id": 100003, "gun_with_user_id": 1001, "num": 1})
d = l1_now()
check("favor +10000", gun(d)["favor"] == "1010000", gun(d)["favor"])
check("礼物 5→4", gift_num(d) == "4", gift_num(d))
check("好感响应七键及实增量",
      sorted(r) == ["add_favor", "all_favorup_gun", "gf_gift_after", "gift_with_user_info",
                    "gun_with_user_info", "item_with_user_info", "user_info"]
      and r["add_favor"] == 10000, repr(sorted(r)))

setup("5")
handlers.dispatch("Dorm/giftToSangvis", UID,
                  {"item_id": 100003, "sangvis_with_user_id": 4493, "num": 1})
d = l1_now()
check("铁血 favor +10000", d["sangvis_with_user_info"][0]["favor"] == "510000",
      d["sangvis_with_user_info"][0]["favor"])
check("礼物 5→4", gift_num(d) == "4", gift_num(d))

print("== 2. 库存不足 / 无礼物行 / 无 gift 键 → status 0 且零改动")
for name, kw in (("number=0", dict(gift_number="0")),
                 ("无该礼物行", dict(gift_rows=False))):
    setup(**kw)
    r = handlers.dispatch("Dorm/giftToGun", UID,
                          {"item_id": 100003, "gun_with_user_id": 1001, "num": 1})
    d = l1_now()
    check("%s → status 0" % name, r == {"status": 0}, repr(r))
    check("%s → favor 不动" % name, gun(d)["favor"] == "1000000", gun(d)["favor"])
    check("%s → 库存不写负数/不新建" % name,
          gift_num(d) in (None, "0"), repr(gift_num(d)))

setup("0")
d0 = l1_now()
d0.pop("gift_with_user_info")
tmp_l1.write_text(json.dumps(d0, ensure_ascii=False), encoding="utf-8")
handlers._cache.clear()
r = handlers.dispatch("Dorm/giftToGun", UID,
                      {"item_id": 100003, "gun_with_user_id": 1001, "num": 1})
d = l1_now()
check("gift 键缺失 → status 0", r == {"status": 0}, repr(r))
check("gift 键不被重建", "gift_with_user_info" not in d, repr(list(d)))
check("favor 不动", gun(d)["favor"] == "1000000", gun(d)["favor"])

print("== 3. 未知道具（5087 无该行）→ 拒绝且不白送")
setup("5")
r = handlers.dispatch("Dorm/giftToGun", UID,
                      {"item_id": 999999, "gun_with_user_id": 1001, "num": 1})
d = l1_now()
check("status 0", r == {"status": 0}, repr(r))
check("favor 不动", gun(d)["favor"] == "1000000")
check("礼物不动", gift_num(d) == "5", gift_num(d))
check("_gift_favor(999999) is None", handlers._gift_favor(999999) is None,
      repr(handlers._gift_favor(999999)))
check("_gift_favor(100003) == 10000", handlers._gift_favor(100003) == 10000)
check("_gift_favor(200001) == 0（表内有行）", handlers._gift_favor(200001) == 0,
      repr(handlers._gift_favor(200001)))

print("== 4. 脏参数不再 500")
for bad in ({"item_id": "abc", "gun_with_user_id": 1001, "num": 1},
            {"item_id": 100003, "gun_with_user_id": 1001, "num": "1.5"},
            {"item_id": 100003, "gun_with_user_id": 1001, "num": 0},
            {"item_id": 100003, "gun_with_user_id": 1001, "num": -3},
            {"item_id": "abc", "sangvis_with_user_id": 4493, "num": 1},
            {"item_id": 100003, "sangvis_with_user_id": 4493, "num": "x"}):
    route = ("Dorm/giftToGun" if "gun_with_user_id" in bad
             else "Dorm/giftToSangvis")
    setup("5")
    try:
        r = handlers.dispatch(route, UID, bad)
        check("%s %s → status 0" % (route, bad), r == {"status": 0}, repr(r))
    except Exception as e:  # noqa: BLE001
        check("%s %s → 不抛异常" % (route, bad), False, "%s: %s" % (type(e).__name__, e))
    d = l1_now()
    check("  零改动", gun(d)["favor"] == "1000000" and gift_num(d) == "5")

print("== 5. 数量 / 封顶口径")
setup("5")
handlers.dispatch("Dorm/giftToGun", UID,
                  {"item_id": 100003, "gun_with_user_id": 1002, "num": 3})
d = l1_now()
check("x3 → +30000", gun(d, "1002")["favor"] == "30000", gun(d, "1002")["favor"])
check("x3 → 礼物 5→2", gift_num(d) == "2", gift_num(d))

setup("5", gun_favor="1500000", gun_topl="2000000")
r = handlers.dispatch("Dorm/giftToGun", UID,
                      {"item_id": 100003, "gun_with_user_id": 1001, "num": 1})
d = l1_now()
check("已誓约非三改封顶拒单", r == {"status": 0}, repr(r))
check("封顶 favor 不变", gun(d)["favor"] == "1500000", gun(d)["favor"])
check("封顶不扣礼物（网关走 202，跳过成功回调）", gift_num(d) == "5", gift_num(d))

print("== 6. 未知人形/铁血 → status 0")
setup("5")
check("未知 gun", handlers.dispatch("Dorm/giftToGun", UID,
                                    {"item_id": 100003,
                                     "gun_with_user_id": 999999, "num": 1}) ==
      {"status": 0})
check("未知 sangvis", handlers.dispatch("Dorm/giftToSangvis", UID,
                                        {"item_id": 100003,
                                         "sangvis_with_user_id": 999999,
                                         "num": 1}) == {"status": 0})

print("== 7. 真 l1.json 未被触碰")
check("哈希不变", hashlib.sha256(REAL_L1.read_bytes()).hexdigest() == before)
check("mtime 不变", os.path.getmtime(REAL_L1) == before_mtime)

print("\n结果: %d PASS / %d FAIL %s" % (ok, len(fail), fail if fail else ""))
import shutil  # noqa: E402
shutil.rmtree(tmp, ignore_errors=True)
sys.exit(1 if fail else 0)
