"""GF 本地移植（M1：版本链路打通到 SDK 登录页）。

默认只监听 127.0.0.1 —— MuMu 的 QEMU SLIRP 网络里 guest 用 10.0.2.2 就能打到宿主机
回环，整条游戏链不出网。设备侧用 hosts(bind-mount) 把 sunborngame 域名指到
10.0.2.2，见 tools/setup_device.bat。绑定地址/端口/对外基址/证书路径均可由
GF_* 环境变量覆盖（GF_BIND_HOST / GF_HTTP_PORT / GF_HTTPS_PORT /
GF_PUBLIC_ADDR / GF_PUBLIC_HOST / GF_CERT / GF_KEY / GF_CERT_DIR），默认值不变。

路由（按路径，Host 头仅用于 CDN 分流）：
  /image/ImageConfig.txt 等                 CDN 缓存（server/data/cdn/）
  /index.php?c=game&a=newserverList         服务器列表（transit）
  /passport/web/index.php                   MicaSDK 假登录（任意账号可进）
  /index.php/<wid>/Index/*                  游戏网关（版本闸门等；队列协议在 M2）
  其余                                      记日志 + 404

每次请求全量落盘到 logs/requests.log（表单体前 8KB 内嵌日志），M1 的验收就是
靠这份日志复盘客户端的完整启动序列。
"""
import hashlib
import io
import json
import os
import re
import shutil
import ssl
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import handlers  # 业务接口注册表（server/handlers.py）
import mall_admin_store as mall_store  # /admin 商城管理的落盘层（固定路径）

import audio_dat as audio_dat  # 音频 .dat 确定性配方（与 host 工具共用）
import gfcrypto
import state  # 单一时钟源（GF_CLIENT_NOW 测试钩子，默认关闭）

BASE = os.path.dirname(os.path.abspath(__file__))
CDN_DIR = os.path.join(BASE, "data", "cdn")
CONTENT_DIR = os.path.join(BASE, "content")
PLAYER_DIR = os.path.join(CONTENT_DIR, "player")
LOG_DIR = os.path.join(BASE, "logs")
CERT_DIR = os.environ.get("GF_CERT_DIR") or os.path.join(BASE, "certs")
REQUEST_LOG = os.path.join(LOG_DIR, "requests.log")
CRASH_LOG = os.path.join(LOG_DIR, "crashlog.txt")

# STC 静态表包版本：客户端按 stc_<data_version><md5(data_version)>.zip 取名。
# 默认值保持历史值；tools/build_stc_5209.py 重建 stc_package.zip 后会写
# data/cdn/stc_version.json（32 位十六进制），登录 version 闸门改读新值，
# 客户端即重新拉包。删掉该文件就回到默认版本（可回滚）。
STC_VERSION_FILE = os.path.join(CDN_DIR, "stc_version.json")
DEFAULT_DATA_VERSION = "b2e71f94c05d8a3f6d9c4a8e1f7b3d50"


def data_version():
    """当前 stc 包版本（stc_version.json 优先，坏文件回默认值）。"""
    try:
        with open(STC_VERSION_FILE, encoding="utf-8") as f:
            v = json.load(f).get("data_version")
        if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{32}", v):
            return v
    except (OSError, ValueError):
        pass
    return DEFAULT_DATA_VERSION


# ---------------------------------------------------------------- 管理接口
#
# 所有 /admin* 只服务回环客户端（127.0.0.1 / ::1），不会暴露给 10.0.2.2
# 过来的游戏客户端。HTTP 侧只保留 /admin 说明页；管理页面已迁移到服务端
# App 内的原生界面，接口统一挂在 /admin/api/* 下。
# 商城落盘走 mall_admin_store（固定路径，不接受请求传入的文件名）。
_ADMIN_LOCK = mall_store.admin_lock()

# 仅约束原生设置的 JSON 写接口，文件上传和存档导入有各自的大小限制。
_ADMIN_JSON_LIMITS = {
    "/admin/api/login-bg": 1024,
    "/admin/api/events": 64 * 1024,
    "/admin/api/events/grant-token": 1024,
    "/admin/api/events/win-stage": 1024,
}


class AdminError(Exception):
    """管理接口的可预期错误（回 400，不写 traceback）。"""


def _admin_pages(labels):
    """mall_classification 文本表 → 29 个页签（id 数字升序 = 5136 行序）。"""
    pages = {}
    for key, cn in (labels.get("cls") or {}).items():
        if not isinstance(key, str):
            continue
        if key.startswith("mall_classification-"):
            suffix = key[len("mall_classification-"):]
        elif key.startswith("mall-classification-"):
            suffix = key[len("mall-classification-"):]
        else:
            continue
        if not suffix.isdigit():
            continue
        pid = int(suffix) - 10000000
        if pid < 0 or pid in pages:
            continue
        pages[pid] = str(cn or "")
    return [{"id": str(pid), "cn": pages[pid], "count": 0}
            for pid in sorted(pages)]


def admin_mall_state():
    """GET /admin/api/state 的数据：页签 + 全集商品（type=9 隐藏行也列出）。

    page/price 用 _gem_convert 后的**运行时口径**（活动页代币价搬去 3001
    后用户看到的就是这个），这样页签计数与商店里实际显示一致。
    数据源是官方全集 + 自定义母表（load_catalog），已从当前表删掉的商品
    也会列出（in_current=False），管理页可以重新勾选加回。
    """
    rows = mall_store.load_catalog()
    if not isinstance(rows, list):
        rows = []
    current = mall_store.load_mall([])
    if not isinstance(current, list):
        current = []
    current_ids = {str(r.get("id")) for r in current if isinstance(r, dict)}
    labels = mall_store.load_labels({})
    if not isinstance(labels, dict):
        labels = {}
    mall_labels = labels.get("mall") if isinstance(labels.get("mall"), dict) else {}
    items = []
    counts = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        hidden = str(row.get("type")) == "9"
        try:
            eff = dict(row) if hidden else handlers._gem_convert(dict(row))
        except Exception:
            eff = dict(row)
        rid = str(row.get("id") or "")
        page = str(eff.get("classification_id") or "")
        price = str(eff.get("gemprice") or "0")
        name = str(mall_labels.get(str(row.get("giftbag_name") or "")) or "")
        items.append({"id": rid, "name": name, "page": page,
                      "price": price, "type": str(row.get("type") or ""),
                      "origin": str(row.get("_origin") or "official"),
                      "in_current": rid in current_ids})
        counts[page] = counts.get(page, 0) + 1
    pages = _admin_pages(labels)
    known = {p["id"] for p in pages}
    for pid in sorted(counts):
        if pid not in known:
            pages.append({"id": pid, "cn": "", "count": 0})
    for p in pages:
        p["count"] = counts.get(p["id"], 0)
    return {"pages": pages, "items": items,
            "current_rows": len(current), "catalog_rows": len(rows),
            "full_available": isinstance(mall_store.load_full(None), list)}


def admin_mall_apply(keep, force=False, dry_run=False):
    """按 keep 从全集取行（官方全集 + 自定义母表），已删除商品也能加回。

    keep 里 catalog 不存在的 id 直接忽略。dry_run 只计算行数，不落盘、
    不做任何备份。
    """
    if not isinstance(keep, list):
        raise AdminError("keep 必须是数组")
    if len(keep) > 50000:
        raise AdminError("keep 过大")
    keep_ids = {str(x) for x in keep if isinstance(x, (str, int))}
    with _ADMIN_LOCK:
        catalog = mall_store.load_catalog()
        if not isinstance(catalog, list) or not catalog:
            raise AdminError("商城全集不存在或格式错误")
        rows = mall_store.load_mall([])
        if not isinstance(rows, list):
            rows = []
        new_rows = []
        for row in catalog:
            if not isinstance(row, dict):
                continue
            if str(row.get("id")) not in keep_ids:
                continue
            item = dict(row)
            item.pop("_origin", None)
            new_rows.append(item)
        if not new_rows and rows and not force:
            raise AdminError("拒绝把商城清空：keep 为空但当前表有 %d 行"
                             % len(rows))
        if dry_run:
            return {"ok": True, "rows": len(new_rows), "dry_run": True}
        mall_store.snapshot("apply")
        mall_store.backup_prev()
        mall_store.backup_auto()
        mall_store.write_mall(new_rows)
        logline("admin/mall apply keep=%d -> rows=%d (snapshot apply, "
                "backup mall_info.prev.bak, mall_info.auto.bak)"
                % (len(keep_ids), len(new_rows)))
        return {"ok": True, "rows": len(new_rows)}


def admin_mall_restore():
    """用全集（官方全集 + 自定义母表）重建当前表（先备份当前表）。"""
    with _ADMIN_LOCK:
        catalog = mall_store.load_catalog()
        if not isinstance(catalog, list) or not catalog:
            raise AdminError("商城全集不存在或格式错误")
        rows = []
        for row in catalog:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            item.pop("_origin", None)
            rows.append(item)
        if not rows:
            raise AdminError("商城全集不存在或格式错误")
        mall_store.snapshot("restore")
        mall_store.backup_prev()
        mall_store.backup_before_restore()
        mall_store.write_mall(rows)
        logline("admin/mall restore -> rows=%d (snapshot restore, backup "
                "mall_info.prev.bak, mall_info.before_restore.bak)"
                % len(rows))
        return {"ok": True, "rows": len(rows)}


def admin_mall_undo():
    """取最新快照回滚：写完当前表后消费掉该快照（快照即多级历史栈）。"""
    with _ADMIN_LOCK:
        snaps = mall_store.list_snapshots()
        if not snaps:
            raise AdminError("没有可撤销的操作记录")
        name = snaps[0].get("name")
        rows = mall_store.load_snapshot(name)
        if not isinstance(rows, list):
            raise AdminError("最新的操作快照不可用")
        mall_store.write_mall(rows)
        if not mall_store.delete_snapshot(name):
            logline("!! admin/mall undo 无法删除快照 %s" % name)
        logline("admin/mall undo -> rows=%d (used snapshot %s)"
                % (len(rows), name))
        return {"ok": True, "rows": len(rows), "used": name}


OUTFIT_RATE_HTML = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n<title>宿舍采购 · GF 本地移植</title>\n<style>\n*{box-sizing:border-box}body{margin:0;padding:clamp(18px,6vw,44px);background:#101215;color:#f5f6fa;font:16px/1.55 system-ui,sans-serif;color-scheme:dark}\nmain{max-width:470px;margin:auto}header{color:#ffb12e;font-weight:700;letter-spacing:2px;border-left:4px solid;padding-left:12px}\nh1{margin:24px 0 8px;font-size:27px}p{margin:6px 0 22px;color:#abb3bd;font-size:14px}b{color:#ffb12e}\nform{padding:20px;background:#1c2026;border:1px solid #343a42;border-radius:12px}\nlabel,section{display:flex;align-items:center;justify-content:space-between;gap:8px}input,button{font:inherit;border-radius:7px;color:inherit;border:1px solid #464c54;background:#282d35;min-height:43px}\ninput[type=number]{text-align:center;font-size:21px;width:100px;color:#ffbb49;background:#13161b}\ninput[type=range]{width:100%;margin:14px 0;accent-color:#ffaf1f}\nbutton{flex:1;padding:6px 0;font-weight:600;cursor:pointer}button:active{border-color:#ffaf1f}\n#save{display:block;width:100%;background:#ffad20;color:#16191c;border:none;padding:12px;margin-top:22px;font-size:17px}\n#msg{display:block;margin-top:14px;color:#ffbf55;font-size:14px}small{display:block;color:#a6b0bd;margin:18px 0}\n@media(max-height:500px){body{padding:12px}h1{font-size:20px;margin:4px 0}form{padding:12px}p,#save,#msg{margin:6px 0}input[type=range]{margin:2px 0}}\n</style><main><header>GF 本地移植\u3000/\u3000宿舍采购</header>\n<h1>装扮礼物掉落概率</h1><p>当前每抽 <b id="active">@RATE@%</b>，适用于全部年份的采购池。</p>\n<form id="form"><label for="rate">每抽概率<span><input id="rate" type="number" min="0" max="100" step="0.01" inputmode="decimal" required value="@RATE@"> %</span></label>\n<input type="range" aria-label="概率滑块" min="0" max="100" step="0.01" id="slider" value="@RATE@">\n<section><button type="button" data-v="2">默认 2%</button><button type="button" data-v="10">10%</button><button type="button" data-v="50">50%</button><button type="button" data-v="100">100%</button></section>\n<button id="save">保存设置</button><output id="msg" role="status">保存后从下一抽生效，重启后保留。</output></form>\n<small>每抽独立计算。0% 只出家具，100% 每抽都出装扮礼物。装扮可能重复，赠送给对应人形后解锁。此设置不影响兑换和采购价格。</small></main>\n<script>\nconst el=id=>document.getElementById(id),box=el("rate"),slider=el("slider"),msg=el("msg");\nfunction edit(v){box.value=v;slider.value=v;msg.textContent="修改后请点保存设置。"}\nslider.oninput=()=>edit(slider.value);\nbox.oninput=()=>{slider.value=box.value;msg.textContent="修改后请点保存设置。"};\ndocument.querySelectorAll("[data-v]").forEach(b=>b.onclick=()=>edit(b.dataset.v));\nel("form").onsubmit=async e=>{e.preventDefault();el("save").disabled=true;\ntry{const r=await fetch("/admin/api/outfit-rate",{method:"POST",headers:{"Content-Type":"application/json","X-GF-Rate":"1"},body:JSON.stringify({percent:box.value})});\nconst data=await r.json();if(!r.ok||!data.ok)throw Error();\nel("active").textContent=data.percent+"%";msg.textContent="已保存 "+data.percent+"%，下一抽生效。";}\ncatch{msg.textContent="保存失败，请确认服务已启动，输入 0 至 100，最多两位小数。";}\nfinally{el("save").disabled=false;}};\nwindow.addEventListener("pageshow",e=>{if(e.persisted)location.reload()});\n</script></html>'

ADMIN_HOME_HTML = (
    "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
    "<title>GF 管理</title></head><body style=\"font:15px/1.6 sans-serif;"
    "padding:24px\"><h1>GF 管理</h1>"
    "<p><a href='/admin/rate'>调整宿舍采购装扮概率</a>　其他管理功能请打开服务端 App。</p></body></html>"
)

# ---------------------------------------------------------------- 管理接口
#
# /admin 只服务回环客户端；管理页面已迁移到服务端 App 内的原生界面，HTTP 侧
# 只保留一个说明页。资源接口的沙箱规则：
#   * 请求路径必须是相对路径，首段只能是 data/content/certs；
#   * 拒绝盘符（C:）、绝对路径、空段、. / ..、冒号（NTFS ADS）、Windows
#     设备名（CON/NUL/COM1...）以及以点或空格结尾的段；
#   * 拼出绝对路径后再用 os.path.realpath 复核，解析结果必须仍落在白名单
#     根内（符号链接跳出白名单一律拒绝）；
#   * 目录列表跳过 realpath 越界的条目；下载按 64KB 分块写 socket，支持
#     单段 Range，不会把大文件整份读进内存。
_ADMIN_RESOURCE_ROOTS = ("data", "content", "certs")
_ADMIN_UPLOAD_MAX = 64 * 1024 * 1024
_ADMIN_BACKUP_UPLOADS = os.path.join(BASE, "data", "backup_uploads")
_ADMIN_SAVE_BACKUP_ROOT = os.path.join(BASE, "backup")
_ADMIN_STAMP_RE = re.compile(r"^[0-9]{8}-[0-9]{6}$")
_ADMIN_SAVE_FILES = (
    "content/player/l1.json",
    "content/player/mail.json",
    "content/player/mission_reward_ledger.json",
    "data/battle_state.json",
    "data/career_claim_ledger.json",
    "data/daily_quest_state.json",
    "data/quest_claim_ledger.json",
    "data/friend_state.json",
    "data/friends.json",
)
_ADMIN_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % i for i in range(1, 10)]
    + ["LPT%d" % i for i in range(1, 10)])

# 存档槽（r47）：saves 目录 = BASE/saves，设备上 <ext>/gfserver/server/saves/，
# 与 backup/ 平级；Payload.ensure 在 ready 时不重解 server.zip、ensureCode 只搬
# *.py，槽不会被启动覆盖。绝不放 backup/ 下（会混进 _admin_save_backups 的
# stamp 正则目录）。频繁切槽会让 backup/ stamp 目录持续累积（列表只显示 20 个
# 但全留盘）——UI 文案已提醒。
_ADMIN_SLOT_ROOT = os.path.join(BASE, "saves")
_ADMIN_SLOT_RE = re.compile(r"^[0-9A-Za-z_\-]{1,40}$")

SERVER_VERSION = "0.1"
_PROCESS_START = time.monotonic()


def _admin_q(qs, name, default=""):
    vals = qs.get(name)
    return vals[0] if vals else default


def _admin_json_body(body):
    try:
        req = json.loads(body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        raise AdminError("请求不是合法 JSON")
    if not isinstance(req, dict):
        raise AdminError("请求必须是对象")
    return req


def _admin_bad_part(part):
    """单个路径段是否危险（空 / . / ..、ADS 冒号、Windows 设备名）。"""
    if part in ("", ".", "..") or ":" in part:
        return True
    if part.endswith((".", " ")):
        return True
    stem = part.split(".", 1)[0].upper()
    return stem in _ADMIN_RESERVED_NAMES


def _admin_under_whitelist(path):
    real = os.path.realpath(path)
    for name in _ADMIN_RESOURCE_ROOTS:
        root = os.path.realpath(os.path.join(BASE, name))
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def _admin_sandbox_path(rel, allow_root=False):
    """请求相对路径 → (realpath, 规范化相对路径)；非法路径抛 AdminError。"""
    if not isinstance(rel, str):
        raise AdminError("path 必须是字符串")
    norm = rel.replace("\\", "/")
    if "\x00" in norm:
        raise AdminError("path 含非法字符")
    if norm in ("", "."):
        if allow_root:
            return os.path.realpath(BASE), ""
        raise AdminError("path 不能为空")
    if re.match(r"^[A-Za-z]:", norm) or norm.startswith("/"):
        raise AdminError("不允许绝对路径或盘符")
    parts = norm.split("/")
    if any(_admin_bad_part(p) for p in parts):
        raise AdminError("path 含非法路径段")
    if parts[0] not in _ADMIN_RESOURCE_ROOTS:
        raise AdminError("path 只允许 data/content/certs 下的相对路径")
    root = os.path.realpath(os.path.join(BASE, parts[0]))
    full = os.path.realpath(os.path.join(root, *parts[1:]))
    # realpath 后再次确认仍在该白名单根内（防符号链接跳出）。
    if full != root and not full.startswith(root + os.sep):
        raise AdminError("path 经 realpath 解析后越出白名单")
    return full, "/".join(parts)


def _admin_dir_entries(dir_rel):
    full, norm = _admin_sandbox_path(dir_rel, allow_root=True)
    if not os.path.isdir(full):
        raise AdminError("目录不存在")
    if norm == "":
        names = list(_ADMIN_RESOURCE_ROOTS)
    else:
        try:
            names = sorted(os.listdir(full))
        except OSError as e:
            raise AdminError("目录不可读: %s" % e)
    entries = []
    for name in names:
        path = os.path.join(full, name)
        if not _admin_under_whitelist(path):
            continue
        real = os.path.realpath(path)
        try:
            is_dir = os.path.isdir(real)
            st = os.stat(real)
        except OSError:
            continue
        if norm == "" and not is_dir:
            continue
        entries.append({"name": name, "is_dir": bool(is_dir),
                        "bytes": 0 if is_dir else int(st.st_size),
                        "mtime": int(st.st_mtime)})
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    return norm, entries


def _admin_content_type(name):
    if name.lower().endswith((".json", ".py", ".txt")):
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def _admin_parse_range(value, size):
    """单段 Range → (start, end) 闭区间；不支持/非法回 None（回 200 全量）。"""
    if not value:
        return None
    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", value)
    if not m:
        return None
    first, last = m.group(1), m.group(2)
    if not first and not last:
        return None
    if not first:
        n = int(last)
        if n <= 0 or size <= 0:
            return None
        return max(0, size - n), size - 1
    start = int(first)
    if start >= size:
        return None
    end = int(last) if last else size - 1
    if end < start:
        return None
    return start, min(end, size - 1)


def _admin_backup_path(root, rel):
    """root/<yyyyMMdd-HHmmss>/<rel>；同一秒重名时加 -2/-3 避免覆盖留底。"""
    parts = rel.replace("\\", "/").split("/")
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise AdminError("备份相对路径非法")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while True:
        base = os.path.join(root, stamp if n == 1 else "%s-%d" % (stamp, n))
        dst = os.path.join(base, *parts)
        if not os.path.exists(dst):
            return dst
        n += 1


def _admin_copy_backup(src, rel, root):
    dst = _admin_backup_path(root, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def _admin_upload_file(rel, body):
    norm = rel.replace("\\", "/") if isinstance(rel, str) else ""
    parts = norm.split("/")
    if (not norm or parts[0] not in _ADMIN_RESOURCE_ROOTS
            or any(_admin_bad_part(p) for p in parts)):
        raise AdminError("path 只允许 data/content/certs 下的相对路径")
    base_real = os.path.realpath(BASE)
    root_real = os.path.realpath(os.path.join(base_real, parts[0]))
    target = os.path.realpath(os.path.join(base_real, norm))
    if os.path.commonpath([root_real, target]) != root_real:
        raise AdminError("上传目标经解析后越出白名单")
    if os.path.isdir(target):
        raise AdminError("目标是目录，不能上传")
    if os.path.exists(target) and not os.path.isfile(target):
        raise AdminError("目标不是普通文件")
    if os.path.isfile(target):
        _admin_copy_backup(target, "/".join(parts), _ADMIN_BACKUP_UPLOADS)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".upload.tmp"
    tmp_real = os.path.realpath(tmp)
    if os.path.commonpath([root_real, tmp_real]) != root_real:
        raise AdminError("上传临时文件越出白名单")
    try:
        Path(tmp_real).write_bytes(body)
        os.replace(tmp_real, target)
    except BaseException:
        try:
            os.unlink(tmp_real)
        except OSError:
            pass
        raise
    return {"ok": True, "path": "/".join(parts), "bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest()}


def _admin_delete_file(rel):
    full, norm = _admin_sandbox_path(rel)
    if os.path.isdir(full):
        raise AdminError("不允许删除目录")
    if not os.path.isfile(full):
        raise AdminError("文件不存在或不是普通文件")
    dst = _admin_copy_backup(full, norm, _ADMIN_BACKUP_UPLOADS)
    Path(full).unlink()
    return {"ok": True,
            "moved_to": os.path.relpath(dst, BASE).replace(os.sep, "/")}


# ---- 管理台「玩家资源」编辑 -------------------------------------------
# 四项基础资源（mp/ammo/mre/part）客户端顶栏从 explore_info 重建，必须与
# user_info 双写；货币/经验只落 user_info。字段白名单写死在服务端，客户端
# 只负责渲染，省得两边各维护一份。
_ADMIN_PLAYER_FIELDS = (
    ("mp", "人力", True),
    ("ammo", "弹药", True),
    ("mre", "口粮", True),
    ("part", "零件", True),
    ("gem", "钻石", False),
    ("core", "核心", False),
    # coin1 是宿舍电池（handlers.build_coin 的落账字段）。coin2/coin3 在原版
    # 存档里有值，但游戏主界面不显示、服务端也从不写，故不列出来。
    ("coin1", "电池", False),
    # 512/513 的道具名（5000 表 sangvis_core1/2 → 语言表）
    ("sangvisCoreA", "超星内核", False),
    ("sangvisCoreB", "暗星内核", False),
    ("experience", "指挥官经验", False),
)
_ADMIN_INT_MAX = 999999999


def _admin_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _admin_player_read():
    """读玩家资源快照，扁平化成客户端直接渲染的条目列表。"""
    d = state.load()
    u = d.get("user_info") or {}
    ex = d.get("explore_info") or {}
    items = []
    for key, label, wallet in _ADMIN_PLAYER_FIELDS:
        raw = ex.get(key) if wallet and ex.get(key) is not None else u.get(key)
        items.append({"key": key, "label": label, "wallet": wallet,
                      "value": _admin_int(raw)})
    return {"ok": True, "uid": str(u.get("id") or ""),
            "name": str(u.get("name") or ""), "items": items}


def _admin_player_write(req):
    """按白名单写回玩家资源；wallet 字段同时写 user_info 与 explore_info。"""
    fields = req.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise AdminError("fields 不能为空")
    known = {key: (label, wallet) for key, label, wallet in _ADMIN_PLAYER_FIELDS}
    changed = {}

    def apply(d):
        u = d.setdefault("user_info", {})
        ex = d.setdefault("explore_info", {})
        for key, raw in fields.items():
            if key not in known:
                raise AdminError("不认识的字段：%s" % key)
            try:
                val = int(str(raw).strip())
            except (TypeError, ValueError):
                raise AdminError("%s 不是整数：%r" % (known[key][0], raw))
            if val < 0 or val > _ADMIN_INT_MAX:
                raise AdminError("%s 超出范围 0..%d"
                                 % (known[key][0], _ADMIN_INT_MAX))
            u[key] = str(val)
            if known[key][1]:
                ex[key] = str(val)
            changed[key] = val

    state.mutate(apply, "admin: 玩家资源 " + ", ".join(
        "%s=%s" % (k, v) for k, v in sorted(changed.items())))
    return {"ok": True, "changed": changed}


def _admin_save_current():
    rel = "content/player/l1.json"
    full = os.path.join(BASE, "content", "player", "l1.json")
    out = {"path": rel, "bytes": 0, "mtime": 0,
           "uid": None, "name": None, "experience": None}
    try:
        st = os.stat(full)
    except OSError:
        return out
    out["bytes"] = int(st.st_size)
    out["mtime"] = int(st.st_mtime)
    try:
        with open(full, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return out
    info = data.get("user_info") if isinstance(data, dict) else None
    if isinstance(info, dict):
        out["uid"] = info.get("id")
        out["name"] = info.get("name")
        out["experience"] = info.get("experience")
    return out


def _admin_save_backups():
    out = []
    try:
        names = os.listdir(_ADMIN_SAVE_BACKUP_ROOT)
    except OSError:
        return out
    stamps = [n for n in names
              if _ADMIN_STAMP_RE.fullmatch(n)
              and os.path.isdir(os.path.join(_ADMIN_SAVE_BACKUP_ROOT, n))]
    stamps.sort(reverse=True)
    for stamp in stamps[:20]:
        base = os.path.join(_ADMIN_SAVE_BACKUP_ROOT, stamp)
        files = []
        for root, dirs, fnames in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs
                       if not os.path.islink(os.path.join(root, d))]
            for name in fnames:
                path = os.path.join(root, name)
                if os.path.islink(path):
                    continue
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                rel = os.path.relpath(path, base).replace(os.sep, "/")
                files.append({"rel": rel, "bytes": int(st.st_size)})
        files.sort(key=lambda item: item["rel"])
        out.append({"stamp": stamp, "dir": "backup/" + stamp, "files": files})
    return out


def _admin_next_backup_stamp(exclude=None):
    for _ in range(40):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if stamp != exclude and not os.path.exists(
                os.path.join(_ADMIN_SAVE_BACKUP_ROOT, stamp)):
            return stamp
        time.sleep(0.1)
    raise AdminError("备份目录名冲突，请稍后重试")


def _admin_swap_save(items, exclude=None):
    """契约文件替换共享件（r47 拆自 _admin_restore_save，apply/restore 共用）：
    先把 BASE 下现存的契约文件逐个备份到 backup/<新 stamp>（新备份 stamp；
    exclude 传调用方正在读取的 stamp，防同秒目录名撞车），再逐文件
    copy2→*.restore.tmp→os.replace 原子替换（失败 unlink tmp 重抛）。
    items = [(rel, 源文件绝对路径)]。返回 {'backup_stamp': now}。
    并发口径：业务写盘走 state.save 的 tmp+replace，备份读到的要么是完整
    旧档要么是完整新档，不撕裂；备份完成到替换完成之间的游戏写入会丢
    （人在回路操作，可接受）。"""
    now = _admin_next_backup_stamp(exclude=exclude)
    backup_dir = os.path.join(_ADMIN_SAVE_BACKUP_ROOT, now)
    for rel in _ADMIN_SAVE_FILES:
        cur = os.path.join(BASE, rel)
        if not os.path.isfile(cur):
            continue
        dst = os.path.join(backup_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(cur, dst)
    for rel, src_path in items:
        # rel 来自 _ADMIN_SAVE_FILES 固定白名单；单参 join 同 export 口径。
        dst = os.path.join(BASE, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + ".restore.tmp"
        try:
            shutil.copy2(src_path, tmp)
            os.replace(tmp, dst)
            if rel == "content/player/l1.json":
                # copy2 保留旧时间戳。换档后不能让等时旧档命中登录或业务缓存。
                from handlers_impl import common
                with common._lock:
                    common._cache.pop("l1", None)
                with _L1_LOCK:
                    _L1_CACHE.update(mtime=None, text=None)
                with _UID_LOCK:
                    _UID_CACHE.update(mtime=None, uid=None)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return {"backup_stamp": now}


def _admin_restore_save(stamp):
    if not isinstance(stamp, str) or not _ADMIN_STAMP_RE.fullmatch(stamp):
        raise AdminError("stamp 必须匹配 yyyyMMdd-HHmmss")
    src = os.path.join(_ADMIN_SAVE_BACKUP_ROOT, stamp)
    if not os.path.isdir(src):
        raise AdminError("备份不存在: %s" % stamp)
    src_real = os.path.realpath(src)
    items = []
    for rel in _ADMIN_SAVE_FILES:
        real = os.path.realpath(os.path.join(src_real, *rel.split("/")))
        if real != src_real and not real.startswith(src_real + os.sep):
            raise AdminError("备份内路径越界: %s" % rel)
        if os.path.isfile(real):
            items.append((rel, real))
    if not items:
        raise AdminError("备份里没有可恢复的契约文件")
    res = _admin_swap_save(items, exclude=stamp)
    logline("admin/save restore stamp=%s files=%d backup=%s"
            % (stamp, len(items), res["backup_stamp"]))
    return {"ok": True, "restored": [rel for rel, _ in items],
            "backup_stamp": res["backup_stamp"]}


def _admin_export_zip():
    buf = io.BytesIO()
    included = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in _ADMIN_SAVE_FILES:
            # rel 来自 _ADMIN_SAVE_FILES 固定白名单（无目录上跳成分、无盘符）；
            # 单参 join 在 Windows 下生成混合分隔符路径，isfile/写入均可用。
            full = os.path.join(BASE, rel)
            if not os.path.isfile(full):
                continue
            zf.write(full, rel)
            included.append(rel)
    uid = _admin_save_current().get("uid")
    uid = re.sub(r"[^0-9A-Za-z_-]", "", str(uid)) if uid is not None else ""
    name = "save-%s-%s.gfsave.zip" % (uid or "unknown",
                                      time.strftime("%Y%m%d"))
    return name, buf.getvalue(), included


def _admin_slot_path(name):
    """槽名 → saves 下 zip 绝对路径。三道防线：
    1. _ADMIN_SLOT_RE.fullmatch：只放字母数字下划线连字符，禁点号/斜杠/空格；
       禁点号同时防掉拼接后缀穿越（name+'..'+后缀 形态被白名单挡住）。
    2. _admin_bad_part(name+'.gfsave.zip')：拦 Windows 保留设备名
       （'con' 本身过字母数字白名单，没有这道会在 NTFS 上建出设备文件）。
    3. realpath 复核落在 _ADMIN_SLOT_ROOT 内（防符号链接跳出）。"""
    if not isinstance(name, str) or not _ADMIN_SLOT_RE.fullmatch(name):
        raise AdminError("槽名只能含字母数字_-，1-40 字")
    if _admin_bad_part(name + ".gfsave.zip"):
        raise AdminError("槽名是 Windows 保留设备名")
    root = os.path.realpath(_ADMIN_SLOT_ROOT)
    full = os.path.realpath(os.path.join(root, name + ".gfsave.zip"))
    if not (full == root or full.startswith(root + os.sep)):
        raise AdminError("槽路径越界")
    return full


def _admin_list_slots():
    """GET /admin/api/slots 数据。saves 下 *.gfsave.zip（stem 过槽名正则）
    按 mtime 降序、上限 50。每项用 zip 内 'content/player/l1.json' 读
    user_info.id/name（仿 _admin_save_current）；坏 zip/坏 JSON 该项置
    broken=True、uid/playerName=None，不整页 500（列表页空了用户连删都删
    不了——delete 不依赖列表可单独按名调）。"""
    out = []
    try:
        names = os.listdir(_ADMIN_SLOT_ROOT)
    except OSError:
        return out
    rows = []
    for name in names:
        if not name.endswith(".gfsave.zip"):
            continue
        stem = name[:-len(".gfsave.zip")]
        if not _ADMIN_SLOT_RE.fullmatch(stem):
            continue
        full = os.path.join(_ADMIN_SLOT_ROOT, name)
        if not os.path.isfile(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        rows.append({"name": stem, "bytes": int(st.st_size),
                     "mtime": int(st.st_mtime), "full": full})
    rows.sort(key=lambda r: -r["mtime"])
    for r in rows[:50]:
        uid = None
        pname = None
        broken = False
        try:
            with zipfile.ZipFile(r["full"]) as zf:
                data = json.loads(zf.read("content/player/l1.json")
                                  .decode("utf-8"))
            info = data.get("user_info") if isinstance(data, dict) else None
            if isinstance(info, dict):
                uid = info.get("id")
                pname = info.get("name")
        except Exception:                  # noqa: BLE001
            broken = True                  # 坏 zip / 缺 l1.json / 坏 JSON
        out.append({"name": r["name"], "bytes": r["bytes"],
                    "mtime": r["mtime"], "uid": uid, "playerName": pname,
                    "broken": broken})
    return out


def _admin_capture_slot(name):
    """POST /admin/api/slots/capture：当前存档打成一个槽。口径永远与导出
    按钮一致（整体复用 _admin_export_zip）。isfile 即拒——不许静默覆盖同名
    槽（槽不在 backup/ 体系内，一次误点就把好槽冲掉且无兜底；覆盖先 delete）。"""
    path = _admin_slot_path(name)          # realpath 复核过在 saves 根内
    if os.path.isfile(path):
        raise AdminError("槽已存在: %s" % name)
    os.makedirs(_ADMIN_SLOT_ROOT, exist_ok=True)
    _name, payload, included = _admin_export_zip()
    fd, tmp = tempfile.mkstemp(dir=_ADMIN_SLOT_ROOT, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    logline("admin/slot capture name=%s files=%d bytes=%d"
            % (name, len(included), len(payload)))
    return {"ok": True, "name": name, "bytes": len(payload),
            "included": included}


def _admin_apply_slot(name):
    """POST /admin/api/slots/apply：先备份现档再套用槽。成员名与
    _ADMIN_SAVE_FILES 做**白名单交集**（只收契约内成员），提取用
    zf.extract（zipfile 内建 zip-slip 防护）；'content/player/l1.json'
    必须在内（同 SaveImport.java REQUIRED 口径），缺了回 400 而不是只换
    可选文件——账号身份不明的档不许顶掉现档。从槽内 l1.json 读新 uid 回
    给 UI。不做身份归一——槽是本服务端导出的档，SaveImport.normalizeIdentity
    只针对外部包。切档后新 uid 要等客户端重新登录走 issue_session 注册
    （_ACCOUNT_UID/SESSIONS 是 import 期求值），UI 文案必须写明。"""
    path = _admin_slot_path(name)          # realpath 复核过在 saves 根内
    if not os.path.isfile(path):
        raise AdminError("槽不存在: %s" % name)
    items = []
    new_uid = None
    res = None
    with zipfile.ZipFile(path) as zf:
        member_names = set(zf.namelist())
        allowed = [rel for rel in _ADMIN_SAVE_FILES if rel in member_names]
        if "content/player/l1.json" not in allowed:
            raise AdminError("槽里没有 l1.json，不是合法存档")
        try:
            data = json.loads(zf.read("content/player/l1.json")
                              .decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise AdminError("槽内 l1.json 不是合法 JSON")
        info = data.get("user_info") if isinstance(data, dict) else None
        if not isinstance(info, dict) or info.get("id") in (None, ""):
            raise AdminError("槽内 l1.json 缺 user_info.id")
        new_uid = info.get("id")
        os.makedirs(_ADMIN_SLOT_ROOT, exist_ok=True)
        tmpdir = tempfile.mkdtemp(dir=_ADMIN_SLOT_ROOT)
        try:
            for rel in allowed:
                dest = zf.extract(rel, tmpdir)   # zipfile 内建 zip-slip 防护
                items.append((rel, dest))
            # Legacy saves predate mail.json. Seed an empty, account-local inbox.
            if "content/player/mail.json" not in allowed:
                mail_file = os.path.join(tmpdir, "content", "player", "mail.json")
                with open(mail_file, "w", encoding="utf-8") as inbox:
                    inbox.write("[]")
                items.append(("content/player/mail.json", mail_file))
            with state._lock:
                prior_uid = str(account_uid())
                # 自动备份适用于任意正式账号，不再对默认号/历史测试号设白名单。
                if prior_uid and prior_uid != str(new_uid):
                    autoslot = _admin_slot_path("Auto_" + prior_uid)
                    _, payload, _ = _admin_export_zip()
                    with zipfile.ZipFile(io.BytesIO(payload)) as snap:
                        oldinfo = json.loads(snap.read("content/player/l1.json"))["user_info"]
                        if str(oldinfo["id"]) != prior_uid or snap.testzip() is not None:
                            raise AdminError("自动备份失败，未切档")
                    with open(autoslot + ".writing", "wb") as out:
                        out.write(payload)
                    os.replace(autoslot + ".writing", autoslot)
                res = _admin_swap_save(items)
                # The previous slot has just been backed up. Never inherit
                # its optional state when the selected slot omits a ledger.
                selected = {rel for rel, _ in items}
                for rel in _ADMIN_SAVE_FILES:
                    if rel not in selected:
                        path = os.path.join(BASE, rel)
                        if os.path.isfile(path):
                            os.remove(path)
                try:
                    from handlers_impl.battle import _BATTLE, _load_battle_state, BATTLE_AP_PER_TURN
                    _BATTLE.clear()
                    _BATTLE.update(mission_id=0, spot_id=0, spot_act_info=[], belong=None,
                                   turn=1, ap=BATTLE_AP_PER_TURN, seed=0, pending_spot_change=[],
                                   turn_ended=0, support_limit=-1, support_team_ids=[], support_result={})
                    _load_battle_state()
                except Exception:
                    logline("slot: restart for battle cache refresh")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    logline("admin/slot apply name=%s files=%d backup=%s"
            % (name, len(items), res["backup_stamp"]))
    return {"ok": True, "applied": [rel for rel, _ in items],
            "backup_stamp": res["backup_stamp"], "uid": new_uid}


def _admin_delete_slot(name):
    """POST /admin/api/slots/delete：删槽。不可恢复（capture 不许覆盖就是
    为了让误打的好槽能被 delete 后重打）。"""
    path = _admin_slot_path(name)          # realpath 复核过在 saves 根内
    if not os.path.isfile(path):
        raise AdminError("槽不存在: %s" % name)
    os.remove(path)
    logline("admin/slot delete name=%s" % name)
    return {"ok": True, "name": name}


def _admin_log_path(name):
    if not isinstance(name, str) or not name:
        raise AdminError("name 不能为空")
    if ("\x00" in name or ":" in name or "/" in name or "\\" in name
            or name in (".", "..") or name != os.path.basename(name)):
        raise AdminError("name 只能是 logs 下的文件名")
    full = os.path.realpath(os.path.join(LOG_DIR, name))
    root = os.path.realpath(LOG_DIR)
    if not full.startswith(root + os.sep):
        raise AdminError("name 越出 logs 目录")
    if not os.path.isfile(full):
        raise AdminError("日志文件不存在: %s" % name)
    return full


def _admin_log_items():
    items = []
    try:
        names = os.listdir(LOG_DIR)
    except OSError:
        return items
    for name in names:
        if not name.lower().endswith((".log", ".txt")):
            continue
        full = os.path.join(LOG_DIR, name)
        if not os.path.isfile(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        items.append({"name": name, "bytes": int(st.st_size),
                      "mtime": int(st.st_mtime)})
    items.sort(key=lambda item: (-item["mtime"], item["name"]))
    return items


def _admin_tail_lines(full, want):
    with open(full, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        chunks = []
        newlines = 0
        while pos > 0 and newlines <= want:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step)
            chunks.append(chunk)
            newlines += chunk.count(b"\n")
    text = b"".join(reversed(chunks)).decode("utf-8", "replace")
    return text.splitlines()[-want:]


def _admin_clear_log(name):
    full = _admin_log_path(name)
    Path(full).write_bytes(b"")
    return {"ok": True, "name": name, "bytes": 0}


def _admin_health():
    def rows(fn):
        try:
            data = fn()
            return len(data) if isinstance(data, list) else 0
        except Exception:
            return -1
    try:
        snapshots = len(mall_store.list_snapshots())
    except Exception:
        snapshots = -1
    return {"ok": True, "version": SERVER_VERSION,
            "uptime_sec": max(0, int(time.monotonic() - _PROCESS_START)),
            "mall_rows": rows(lambda: mall_store.load_mall([])),
            "catalog_rows": rows(mall_store.load_catalog),
            "snapshots": snapshots,
            "python": sys.version.split()[0]}


# 明文 ack 端点：响应载荷不走 gzip（见下方响应分支注释）。客户端的
# ConnectionController::CheckONE 用不解压的 AC.AuthCode::Decode 校验
# 「结果 == "[]"」，gzip 载荷会触发「程序运行错误」弹窗（2026-10-05 实证）。
PLAIN_ACK_ROUTES = {"Gun/teamGun", "Gun/teamGuns", "Gun/exchangeTeam",
                    # 工厂人形「立即完成」：RequestQuickDevelopGun::SuccessHandleData
                    # (meta 94909 / VA 0x28170ec) = WWW::get_text → CheckONE，
                    # 不解析响应体；回对象 → 弹「程序运行错误！请重启游戏！」并把
                    # 响应原文糊在对话框里（2026-11-15 实机证）。
                    "Gun/quickDevelop",
                    # 编成确认后的阵型格落账（2026-10-27：未注册会弹
                    # 「程序运行错误！请重新登录！」并强制重登）
                    "Gun/setPosition",
                    "Fairy/teamFairy",
                    "Gun/fixGuns", "Gun/fixFinish", "Gun/quickFix",
                    "Gun/like",
                    "Equip/gunEquip",
                    # 【实现 Squad/ 族时的硬约束，2026-10-12 G-S13 复核】
                    # 待实现的 Squad/fixFinish 与 Squad/researchUp 也是**明文 ack**：
                    # RequestSquadFinishFix::SuccessHandleData / RequestSquadResearchUp::
                    # SuccessHandleData 都是先 WWW::get_text 再 CheckONE（只认 '1'/'[]'），
                    # 注册 handler 时必须同时把这两条加进本集合，否则客户端
                    # ProcessExceptionReport → 弹「程序运行错误」。
                    # 注意别混前缀：Gun/quickFix、Gun/fixFinish 是**人形**修复，
                    # 已实现；Squad/ 前缀是重装部队，尚未实现。
                    # 批量卸下（装备面板「全部卸下」）：RequestEquipUnequip::
                    # SuccessHandleData(0x2b12b8c) 走 WWW::get_text → CheckONE
                    # （0x2b12c4c），与 gunEquip 同口径（2026-10-12 内存段
                    # tools/_seg_5.bin 反汇编定案）。
                    "Equip/unequip",
                    # 技能训练完成/极速完成：客户端两个 SuccessHandleData
                    # （RequestSquadFinishSkill 0x2636ef0 / RequestSquadQuickSkill
                    # 0x26388b8）都走 WWW::get_text → ConnectionController::CheckONE
                    # （0x27ab950，「解密结果 == [] 或 1」），不解析响应体；回
                    # '#'+gzip 信封会 CheckONE 失败 → 弹「程序运行错误」且本地
                    # 训练态不清（2026-10-12 反汇编定案）。
                    "Squad/finishSkill", "Squad/quickSkill",
                    "Index/gameSetting", "Index/adjutant",
                    "Dorm/changeSkin", "Dorm/share",
                    # 兵棋编队保存：RequestFlightChessSetTeam::SuccessHandleData
                    # （meta 95780 / VA 0x2b24634）WWW::get_text →
                    # ConnectionController::CheckONE（0x2b246ec），与 Gun/teamGun
                    # 同口径「解密结果 == []」→ 必须走明文 ack，不能带 '#'/gzip
                    # （2026-10-13 反汇编定案，handler 见 handlers.chess_set_team）。
                    "Chess/setTeam",
                    # 实机验收补口（2026-10-13）：
                    # Sangvis/teamSangvis 与 Gun/teamGun 是同一件事（编队整表
                    # 提交，请求都是 team_id + team_set 全槽位表）；Dorm/skinRead
                    # 与已在本集合里的 Dorm/changeSkin、Dorm/share 同族。
                    # 两者未注册时回 '#'+gzip 兜底对象 → 客户端弹「程序运行错误！
                    # 请重新登录！」（实机 s16_teal.png / s60_mem.png），且
                    # crashlog 里没有任何 LitJson 异常 —— 与「按 JSON 解析失败」
                    # 的崩溃形态区分开，正是 CheckONE 失败路径。
                    "Sangvis/teamSangvis", "Dorm/skinRead",
                    # 探索编队保存 / 携带道具保存（2026-10-13 反汇编定案）：
                    # RequestExploreSetItem::SuccessHandleData（meta 95465 /
                    # VA 0x2b18b24）与 RequestExploreSetTeam::SuccessHandleData
                    # 都先 WWW::get_text 再 ConnectionController::CheckONE
                    # （0x2b18bdc / 0x2b18b54），不解析 JSON 体 → 必须走明文
                    # ack（handler 见 handlers.explore_set_team / explore_set_item，
                    # 都回 []）。挂 '#'+gzip 会 CheckONE 失败 → 弹「程序运行错误」。
                    "Explore/setTeam", "Explore/setItem",
                    # 提前返回 / 撤回探索（2026-10-14 反汇编定案）：
                    # RequestExploreCancel::SuccessHandleData（meta 95486 /
                    # VA 0x2b16bec）同样是 WWW::get_text → ConnectionController::
                    # CheckONE，不解析 JSON 体 → 必须明文 ack（handler 见
                    # handlers.explore_cancel，回 []）。实机首爆：未注册 +
                    # '#'+gzip 兜底 → 点「提前返回」弹「程序运行错误！请重新登录！」。
                    "Explore/cancel",
                    # 上限扩充购买（2026-10-24 反汇编定案）：
                    # MallGood::RequestBuyConstructionHandle（VA 0x3809a28）
                    # 也是 WWW::get_text → ConnectionController::CheckONE
                    # （0x03809ae0），只认「解密结果 == []」→ 成功必须明文
                    # 回 []；带 '#'+gzip 会 CheckONE 失败 → 弹「程序运行错误」
                    # （requests.log:165689 实抓 {"type":10,"num":1} 落兜底
                    # 后客户端即弹此窗）。handler 见 handlers.mall_gem_to_max。
                    "Mall/gemToMax",
                    # 工厂补缺曾收到 # 信封后报错重登。APPROX：比照 CheckONE
                    # 成功只回 []，拒单走 __raw_text__，待实测购买回调。
                    "Mall/quickBuyResource",
                    # 人形/重装特效开关（2026-10-13 反汇编定案）：
                    # RequestOnSpecialEffect::SuccessHandleData（meta 95574 /
                    # VA 0x2ea572c）、RequestOffSpecialEffect（meta 95577 /
                    # 0x2ea5144）、RequestSangvisOnSpecialEffect（meta 95665 /
                    # 0x282bbc4）三者都是 WWW::get_text → ConnectionController::
                    # CheckONE，不解析 JSON 体 → 必须明文 ack（handlers 里
                    # gun_on_special_effect / gun_off_special_effect /
                    # sangvis_set_special_effect 都回 []）。挂 '#'+gzip 会
                    # CheckONE 失败 → 弹「程序运行错误！请重新登录！」。
                    "Gun/onSpecialEffect", "Gun/offSpecialEffect",
                    "Sangvis/setSpecialEffect",
                    # 人形技能训练（研发→技能训练→开始训练）：2026-10-14 实机验收
                    # 实证客户端弹「程序运行错误！」——logcat
                    # `Gun/skillUpgrade / ProcessExceptionReport / CheckONE`，
                    # 响应体是带 '#' 的标准信封。反汇编 CheckONE（0x27ab950）：
                    # AuthCode::Decode（0x27aba28，不剥 '#'/不解压）后与常量比，
                    # 常量经 lit_slot 解出（slot 0x7a01c28）= "[]"。
                    # ⇒ 必须明文 ack 且 handler 回 []（handlers.gun_skill_upgrade）。
                    # 客户端字面量表里只有 'Gun/skillUpgrade' 一个；后两个是本地移植
                    # 自造别名（客户端不调），一并按同口径处理。
                    "Gun/skillUpgrade", "Gun/skillUpgradeFinish",
                    "Gun/finishSkillUpgrade",
                    # 工厂族明文 ack（2026-10-15 反汇编定案，全部先 WWW::get_text
                    # 再 ConnectionController::CheckONE 0x27ab950，不解析响应体）：
                    #   Gun/combineGun    RequestCombineHandle meta 78378
                    #                     （0x31a524c 处调 CheckONE；实机扩编弹
                    #                     「程序运行错误」的根因）
                    #   Gun/finishUpgrade 训练正常完成 SkillNormalFinishHandle 63126
                    #   Gun/quickUpgrade  快速训练完成 SkillQuicklyFinishHandle 63131
                    #                     （发送器 ResearchAction::
                    #                     RequestSkillTrainingQuickFinish meta 63128，
                    #                     路由偏移 0x3d8）
                    #   Gun/retireGun     RequestRetireGunHandle meta 79386
                    "Gun/combineGun", "Gun/finishUpgrade", "Gun/quickUpgrade",
                    "Gun/retireGun",
                    # 妖精族明文 ack（2026-10-15 反汇编定案，全部先
                    # WWW::get_text 再 ConnectionController::CheckONE 0x27ab950，
                    # 不解析响应体；handler 见 handlers.py 的 fairy_* 同族函数，
                    # 都回 []）：
                    #   Fairy/adjustConfirm SuccessHandleData meta 95222
                    #                     VA 0x2b1a284（0x2b1a308 bl WWW::get_text、
                    #                     0x2b1a33c bl CheckONE，之后写本地
                    #                     skillGroupId，不碰 JSON）
                    #   Fairy/changeLock    meta 95231 / VA 0x27e7044
                    #   Fairy/changeSkin    meta 95241 / VA 0x27e75ac
                    #   Fairy/modUpdate     meta 95247 / VA 0x2b1b1d4
                    # 漏注册 = 挂 '#'+gzip 信封 → CheckONE 失败 → 弹「程序运行
                    # 错误！请重新登录！」。
                    "Fairy/adjustConfirm", "Fairy/changeLock",
                    "Fairy/changeSkin", "Fairy/modUpdate",
                    # 妖精族另 5 条（2026-10-16 返修）：契约「批次2-8」rules
                    # 7/9/10/11/16 的 quickUpgrade / finishUpgrade / retireFairy /
                    # skillUpgrade / setCollect，契约自述形状未定、客户端也从未调用过
                    # （requests.log 里这 5 条各 8 条全是 127.0.0.1 本地复放）。
                    # 按**同族同动作的实现事实**归为明文 ack：同名兄弟
                    # Gun/quickUpgrade、Gun/finishUpgrade、Gun/skillUpgrade、
                    # Gun/retireGun、Squad/quickSkill、Squad/finishSkill 在本服务端
                    # 全部是 CheckONE 明文 ack；同族本地开关类 adjustConfirm /
                    # changeLock / changeSkin / modUpdate 亦然。处理函数见
                    # handlers.py 的 fairy_quick_upgrade / fairy_finish_upgrade /
                    # fairy_retire / fairy_skill_upgrade / fairy_set_collect（都回
                    # [] 且**不改状态**，只留痕；形状一旦被真机抓到按实抓定形）。
                    "Fairy/quickUpgrade", "Fairy/finishUpgrade", "Fairy/retireFairy",
                    "Fairy/skillUpgrade", "Fairy/setCollect",
                    # 融合势力解析度提升（2026-10-15 反汇编定案）：RequestAddSangvis
                    # Resolution::SuccessHandleData（meta 95653，方法体磁盘加密→从
                    # 内存 dump tools/_seg_6.bin 偏移 0x370e2c 反汇编）是
                    # WWW::get_text → ConnectionController::CheckONE，失败直接 ret，
                    # 成功路径只做本地动作（materials[0] 计数 +1、
                    # SangvisGun::set_resolutionLevel(lv+1)），**整个方法体没有任何
                    # JsonData 调用**（也无 Package::GetPackage）→ 不解析响应体。
                    # 漏注册 = 回 '#'+gzip → CheckONE 失败弹「程序运行错误」
                    # （crashlog:11054-11068 condition="Sangvis/resolution"）且本地
                    # +1 不执行 → 回调 resolutionEffect[resolutionLevel-1] 下标 -1
                    # → IndexOutOfRangeException（crashlog:11080-11084）。
                    # handler 见 handlers.sangvis_resolution（回 []）。
                    "Sangvis/resolution",
                    # 备用宿舍互换装修（2026-10-15 反汇编定案）：RequestSpareRoomSwap::
                    # SuccessHandleData（VA 0x2630150，方法体磁盘密文→从 tools/_seg_4.bin
                    # 反汇编）走 WWW::get_text → ConnectionController::CheckONE(0x27ab950)，
                    # 不解析响应体（同 Equip/unequip、Squad/fixFinish 一族）。
                    # 漏注册 = 回 '#'+gzip → CheckONE 失败弹「程序运行错误」。
                    # handler 见 handlers.dorm_spare_exchange（回 []）。
                    # 注：同族的 Dorm/spare_name_list 与 Dorm/spare_name_modify **不是**
                    # 明文 ack（前者读 JSON 数组、后者读 'name' 键），不能加进来。
                    "Dorm/spare_exchange",
                    # 编队/装备「纪录」族保存端点（2026-10-24，实抓+反汇编定案，
                    # handler 见 handlers.py「预设与纪录」节，都回 []）：
                    #   Gun/preset          RequestSaveGunRecord（meta 55365）
                    #   Gun/presetToTeam    RequestApplyTeamRecord（94873；实抓
                    #                       requests.log:165817）
                    #   Sangvis/preset      RequestSaveSangvisRecord（55367）
                    #   Sangvis/presetToTeam RequestGunApplySangvisTeamRecord（94876）
                    #   Equip/preset        RequestSaveEquipRecord（56300；实抓
                    #                       requests.log:165885）
                    # 同族口径（Gun/teamGun / Sangvis/teamSangvis / Equip/gunEquip
                    # 已实机验证）：保存类先 CheckONE（== "[]"）再本地应用，回
                    # '#'+gzip 信封必弹「程序运行错误」。注意 Equip/presetList
                    # **不在**本集合——RequestGunEquipPresetInfo::
                    # SuccessJsonHandleData（95761 / 0x2e98df8）按 JSON 数组解析，
                    # 必须走标准 '#'+gzip 信封（漏注册时客户端报
                    # "Instance of JsonData is not a dictionary"，
                    # crashlog.txt:12133）。
                    "Gun/preset", "Gun/presetToTeam",
                    "Sangvis/preset", "Sangvis/presetToTeam",
                    "Equip/preset",
                    # 防御演习链两条（2026-10-24 反汇编定案，RequestUrls::.cctor
                    # 0x2372598 静态表 tools/_simrecon_requrls_map.out）：
                    #   Mission/startTrial         RequestDefenseTrialMissionStart
                    #                             ::SuccessHandleData(0x27F0C90)
                    #                             → WWW::get_text(0x27F0D14)
                    #                             → CheckONE(0x27F0D48)，不解析
                    #                             响应体（handler 回 []）。
                    #   Mission/startTrialExercise RequestDefenseTrialBattleStart
                    #                             ::SuccessHandleData(0x27F05C8)
                    #                             → get_text(0x27F064C) → CheckONE
                    #                             (0x27F0680)，同口径。
                    # 同链的 Mission/endTrialExercise / Mission/abortTrial 是
                    # SuccessJsonHandleData（0x27EF47C / 0x27EEA18，读
                    # reward_voucher/guns_real_life/guns_dps），**不是**明文
                    # ack，不能加进来。
                    "Mission/startTrial", "Mission/startTrialExercise",
                    # 融合演习自选奖励（2026-10-24 反汇编定案）：
                    # RequestChooseSangvisDuplicateAward::SuccessHandleData
                    # （0x27E9874）→ WWW::get_text(0x27E98F8) → CheckONE
                    # （0x27E992C），不解析响应体 → 明文 ack（handler 回 []）。
                    # 同族 Sangvis/duplicateBattlefinish 走 Lua 热修的 JSON
                    # 解析（0x2825948 DelegateBridge 转发），不是明文 ack。
                    "Sangvis/duplicateAward",
                    # 格纳库写操作 6 条（2026-11-19 契约批次+反汇编互验，
                    # handler 见 handlers.py「格纳库写操作 10 条补齐」节）：
                    #   Vehicle/setDormVehicle  RequestSetDormVehicle::
                    #                           SuccessHandleData(0x262bfb8)
                    #                           → get_text(0x262c03c) →
                    #                           CheckONE(0x262c070)，响应
                    #                           无键（格纳库「切换成机甲」
                    #                           两条之一）
                    #   Vehicle/fixFinish       RequestVehicleFinishFix::
                    #                           SuccessHandleData(0x2376e84)
                    #                           → get_text(0x2376f18) →
                    #                           CheckONE(0x2376f4c)
                    #   Vehicle/setVisit        RequestAllowVisitVehicleRoom::
                    #                           SuccessHandleData(0x33714e8)
                    #                           全程无 get_text/CheckONE/
                    #                           JsonData（WWWResultHandler
                    #                           明文 ack 族例）
                    #   Vehicle/unlockTechTree  RequestUnlockTechTreeNode::
                    #                           SuccessJsonHandleData
                    #                           (0x2370d30) 不读响应体
                    #   Vehicle/changeComponentLock
                    #                           RequestLockHandle(0x328e418)
                    #                           → get_text(0x328e4ac) →
                    #                           CheckONE(0x328e4e0)
                    #   Vehicle/disassembleComponent
                    #                           RequestRetireComponents::
                    #                           SuccessHandleData(0x281ffb4)
                    #                           → get_text(0x2820060) →
                    #                           CheckONE(0x2820094)
                    # 漏注册 = '#'+gzip 信封解出非 "[]" → CheckONE 失败 →
                    # 弹「程序运行错误！请重新登录！」。注意 Vehicle/fix
                    # **不在**本集合：RequestVehicleStartFix::Request 构造
                    # 的是 JsonWWWResultHandler（0x27b4620），走标准
                    # '#'+gzip 信封，响应是 JSON 数组（handlers.vehicle_fix）。
                    "Vehicle/setDormVehicle", "Vehicle/fixFinish",
                    "Vehicle/setVisit", "Vehicle/unlockTechTree",
                    "Vehicle/changeComponentLock",
                    "Vehicle/disassembleComponent",
                    # ---- 2026-11-19 批量补齐（按取证结论登记）---------------
                    # 本批 61 条全部按既有取证结论（客户端 SuccessHandleData 走
                    # WWW::get_text → ConnectionController::CheckONE，只认解密结果
                    # "[]"，不解析响应体）登记为明文 ack；漏注册 = 回 '#'+gzip
                    # 信封 → CheckONE 失败 → 弹「程序运行错误！请重新登录！」。
                    # Gun/quickDevelop 此前已在集合内（见上方 2026-11-15 条目），
                    # 故本批不含它。
                    # Commander/ 指挥官形象与预设
                    "Commander/changeDressed", "Commander/changeEmoji",
                    "Commander/changeGender", "Commander/savePreset",
                    "Commander/unClockEffect", "Commander/usePreset",
                    # Dorm/ 宿舍
                    "Dorm/data_analysis_finish_all", "Dorm/set_notice",
                    "Dorm/squadGuideFinish",
                    # Equip/ 装备研发采集
                    "Equip/developCollectDel", "Equip/developLogCollect",
                    "Equip/quickDevelop",
                    # Fetter/ 好感度
                    "Fetter/receiveBounty",
                    # Gun/ 人形
                    "Gun/applyShareTeam", "Gun/changeLock",
                    "Gun/developCollectDel", "Gun/developLogCollect",
                    "Gun/setCollect", "Gun/tagLike",
                    # Index/ 主界面杂项
                    "Index/antiIndulgenceChange", "Index/buyerAge",
                    "Index/changeAdjutant", "Index/cheat",
                    "Index/checkOrder", "Index/logCheatContent",
                    "Index/modName", "Index/noticeRead", "Index/quickFix",
                    # 506 的名片保存回调均走 CheckONE，读取名片仍走 JSON。
                    "Friend/setTeam", "Friend/setCard", "Friend/setIntro",
                    "Friend/setMedal", "Friend/setMedalIsVisible", "Friend/setDorm",
                    "Index/setMailLock", "Index/tips", "Index/transferZone",
                    # Outhouse/ 后勤建筑
                    "Outhouse/establish_upgrade",
                    # Returnback/ 回归活动
                    "Returnback/lookVideo",
                    # Sangvis/ 融合势力
                    "Sangvis/applyShareTeam", "Sangvis/changeLock",
                    "Sangvis/changeSkin", "Sangvis/fix", "Sangvis/fixFinish",
                    "Sangvis/retireSangvis", "Sangvis/setCollect",
                    "Sangvis/setPosition", "Sangvis/setSign", "Sangvis/trans",
                    # Squad/ 重装部队（见上方 2026-10-12 硬约束条目）
                    "Squad/fixFinish", "Squad/researchUp",
                    # Targettrain/ 靶场训练
                    "Targettrain/addCollect", "Targettrain/battleLog",
                    "Targettrain/career", "Targettrain/delCollect",
                    "Targettrain/endBattle", "Targettrain/lockCollect",
                    "Targettrain/log",
                    # Theater/ 战区
                    "Theater/abortExercise", "Theater/finishExercise",
                    "Theater/makeConstruction", "Theater/startTheaterBattle",
                    "Theater/startTheaterExercise", "Theater/team",
                    "Theater/teams", "Theater/vote", "Theater/withdrawExercise"}
# 注：Dorm/get_data_cell **不在**上面——它的响应被 RequestDormGetDataCell.
# SuccessJsonHandleData 当 JSON 解析（get_Item("base_cell") 等），必须走
# 标准 '#'+gzip 信封；放 PLAIN_ACK 里会解出非 JSON → "Instance of JsonData
# is not a dictionary"（2026-10-12 实机 logcat 实证）。

# 热更清单（OSS *.txt）内容来源，data/cdn 下的文件名。默认清空版
# ResConfigLocal；C2 预热实验用环境变量切到全清单：
#   GF_MANIFEST=ResConfigLocal.fulltrimmed.bak
MANIFEST_NAME = os.environ.get("GF_MANIFEST", "ResConfigLocal")


def _env_int(name, default=0, lo=None, hi=None):
    """环境变量整数（坏值回 default；给了 lo/hi 时越界也回 default）。"""
    try:
        val = int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        val = int(default)
    if lo is not None and val < lo:
        val = int(default)
    if hi is not None and val > hi:
        val = int(default)
    return val


BIND_HOST = os.environ.get("GF_BIND_HOST") or "127.0.0.1"
PORT_HTTP = _env_int("GF_HTTP_PORT", 80, 1, 65535)
PORT_HTTPS = _env_int("GF_HTTPS_PORT", 443, 1, 65535)
PUBLIC_HOST = os.environ.get("GF_PUBLIC_HOST") or "10.0.2.2"
# 下发给客户端的基址：下游只做字符串拼接、不会补端口，所以 GF_PUBLIC_ADDR
# 必须是完整的 scheme+host[:port]。默认值与历史一致（http://10.0.2.2）；
# 未显式设置时，若 HTTP 端口不是 80 则由 GF_PUBLIC_HOST + 端口派生。
PUBLIC_BASE = (os.environ.get("GF_PUBLIC_ADDR")
               or ("http://" + PUBLIC_HOST
                   + ("" if PORT_HTTP == 80 else ":%d" % PORT_HTTP))).rstrip("/")

# 本地移植自己定值的字段（token 每次登录新生成，不碰任何真实账号）。uid 不写死：
# 按优先级 GF_UID 环境变量 → 存档 l1.json 的 user_info.id → 默认 9900001。
# 导入别人的存档（覆盖 content/player/l1.json）后重启（或下次登录），会话
# uid 自动变成存档里的 id，与客户端本地存档一致。
DEFAULT_UID = "9900001"

# ---- L1 玩家数据（server/content/player/l1.json，改文件即改游戏）-----------
L1_FILE = os.path.join(PLAYER_DIR, "l1.json")
_L1_LOCK = threading.Lock()
_L1_CACHE = {"mtime": None, "text": None}


def load_l1_text():
    """按 mtime 缓存读取 L1 JSON；改文件后无需重启服务端。"""
    path = os.path.realpath(L1_FILE)
    if not path.startswith(os.path.realpath(PLAYER_DIR) + os.sep):
        return None
    with _L1_LOCK:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None
        if _L1_CACHE["mtime"] != mtime:
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
            except (OSError, ValueError):
                # getmtime 之后文件被删/被锁（并发导入存档）/编码坏：本次回
                # None（Index/index 回 error:0 而不是 500），缓存原样保留，
                # mtime 变化后下次重试。
                return None
            # 客户端把 org_bounty_with_user 里出现的每一行都当成「已领取」：
            # GameData::ReadUserInfo（VA 0x210c6d4）在 0x211cc4c 无条件
            # List<int>.Add(listOrgRewardReceived, org_bounty_id)，从不读 get_time
            # （RequestFetterBaseInfo::SuccessJsonHandleData 0x2b1cdac 同样）。
            # 下发全量 123 行 → 内部一览每个等级都判已领、据点总览没有黄色角标。
            # 所以对外只保留真正已领的行；L1 本体不动（领奖要按 org_bounty_id
            # 找到未领行改 get_time）。口径与 Fetter/orgInfo 一致。
            try:
                _obj = json.loads(text)
            except ValueError:
                _obj = None
            if isinstance(_obj, dict) and isinstance(
                    _obj.get("org_bounty_with_user"), list):
                _obj["org_bounty_with_user"] = [
                    r for r in _obj["org_bounty_with_user"]
                    if isinstance(r, dict)
                    and str(r.get("get_time") or "0") != "0"
                ]
                text = json.dumps(_obj, ensure_ascii=False,
                                  separators=(",", ":"))
            _L1_CACHE["text"] = text
            _L1_CACHE["mtime"] = mtime
        return _L1_CACHE["text"]


# ---- 账号 uid（GF_UID → l1.json user_info.id → 默认）----------------------
_UID_LOCK = threading.Lock()
_UID_CACHE = {"mtime": None, "uid": None}


def read_uid_from_l1(path):
    """从存档 JSON 读 user_info.id（字符串化）；缺文件/坏 JSON/缺键回默认 uid。"""
    uid = _read_uid_or_none(path)
    return uid if uid is not None else DEFAULT_UID


def _read_uid_or_none(path):
    """read_uid_from_l1 的内核：读不到/解析失败/缺键回 None（不代答默认值）。

    让 account_uid 能区分「读失败」与「读到的就是默认值」——读成功才落缓存。
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        uid = data["user_info"]["id"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(uid, bool) or not isinstance(uid, (int, str)):
        return None
    uid = str(uid).strip()
    return uid or None


def account_uid():
    """当前账号 uid：GF_UID 环境变量优先，其次 l1.json 的 user_info.id。

    l1 按 mtime 缓存：改存档（导入别人的存档）后无需重启，下次取 uid 即跟随；
    读不到或解析失败回 DEFAULT_UID（与旧行为一致）。
    """
    env = (os.environ.get("GF_UID") or "").strip()
    if env:
        return env
    try:
        mtime = os.path.getmtime(L1_FILE)
    except OSError:
        return DEFAULT_UID
    with _UID_LOCK:
        if _UID_CACHE["mtime"] != mtime or _UID_CACHE["uid"] is None:
            uid = _read_uid_or_none(L1_FILE)
            if uid is None:
                # 读取瞬间不可读/坏档（如导入存档的写锁窗口）：缓存与 mtime
                # 都不更新，下次调用按 mtime 重试（与 load_l1_text「读成功才
                # 更新缓存」同口径）；本次先回默认值。
                return DEFAULT_UID
            _UID_CACHE["mtime"] = mtime
            _UID_CACHE["uid"] = uid
        return _UID_CACHE["uid"]


# ---- 会话（uid -> sign）----------------------------------------------------
# 队列接口 getUidEnMicaQueue 签发 uid+sign；Index/index 与后续所有业务接口都用
# 同一个 sign 解请求 / 封响应。sign 由 openid 确定性派生（32 hex），服务端重启
# 后不变，所以不需要落盘。
def sign_for(openid):
    """会话 sign：32 hex，由 openid 确定性派生（服务端重启后同一个号仍可用）。"""
    return hashlib.sha256(("gfserver:" + openid).encode("utf-8")).hexdigest()[:32]


def _openid_for(uid):
    """uid -> 本地 open_id（与历史 loc_openid_9900001 同构；sign 的派生源）。"""
    return "loc_openid_" + uid


_ACCOUNT_UID = account_uid()
_ACCOUNT_OPENID = _openid_for(_ACCOUNT_UID)
# LOCAL_SIGN 旧名保留：tools/_m33verify/s2_equip_dryrun.py 引用 gfserver.LOCAL_SIGN。
# 存档 id 仍为 9900001 时，openid 与 sign 的取值和历史完全一致。
LOCAL_SIGN = sign_for(_ACCOUNT_OPENID)
SESSIONS = {_ACCOUNT_UID: {"openid": _ACCOUNT_OPENID, "sign": LOCAL_SIGN}}


def issue_session(openid):
    """给 openid 签发（或复用）uid+sign。uid 跟随存档（account_uid）。"""
    uid = account_uid()
    local_openid = _openid_for(uid)
    if openid in ("", local_openid):
        sign = sign_for(local_openid)
        SESSIONS[uid] = {"openid": local_openid, "sign": sign}
        return uid, sign
    for u, rec in SESSIONS.items():
        if u == uid and rec.get("openid") == openid:
            return u, rec["sign"]
    sign = sign_for(openid)
    SESSIONS[uid] = {"openid": openid, "sign": sign}
    return uid, sign


def sign_of(uid):
    """按 uid 取会话 sign；未知 uid 回 None。"""
    rec = SESSIONS.get(uid)
    return rec["sign"] if rec else None


_log_lock = threading.Lock()

# CDN 缓存白名单：名字 -> 绝对路径。由目录枚举生成，请求里的路径字符串只用于
# 查这张表，从不参与磁盘路径拼接（杜绝穿越）。
_CDN_FILES = {}

# 热更资源包（/android3060/*.ab）白名单，同上：按 basename 查表。
# 客户端请求名 = <62字符hash前缀><内容名>.ab（前缀来自其内置 ResConfig），
# 而清单/产物命名是 <32位清单hash><归一化内容名>.ab —— 前缀不同、内容名相同。
# 兜底匹配用清单导出的内容名表（data/android_keys.json，tools/trim_manifest.py
# --emit keys 生成）：取请求名的最长匹配内容名，再找以它结尾的产物文件。
ANDROID_DIR = os.path.join(CDN_DIR, "android3060")

ANDROID_KEYS_FILE = os.path.join(BASE, "data", "android_keys.json")
_ANDROID_FILES = {}
_ANDROID_KEYS = []
_ANDROID_STAMP = None
_CONTENT_KEYS = []
# 目录索引整体发布锁。客户端首次下载会并发几十个请求，同时每个 .dat 生成又
# 会改变目录 mtime；若一边 clear 原字典、一边 os.scandir，其他线程会看到
# “空洞”，把明明存在的裸音频报成 missing。扫描完成后只做一次引用替换，读
# 者永不看见半成品；生成后的补登记也在本锁内完成。
_ANDROID_INDEX_LOCK = threading.RLock()

# 音频 .dat 索引：resname -> (fileName, sizeOriginal, fileHash, dat_sha1,
# dat_size)，由 tools/regen_audio_dat.py 写入 server/audio_index.py（随
# server-code.zip 下发）。索引缺失时为 None，.dat 逻辑仍能按清单外的
# 「无索引」路径安全返回 404（不会喂错误字节）。
_AUDIO_INDEX = None


def load_audio_index():
    """加载音频 .dat 索引；缺失/损坏时不崩（返回 {}）。"""
    global _AUDIO_INDEX
    if _AUDIO_INDEX is not None:
        return _AUDIO_INDEX
    try:
        import audio_index
        rows = getattr(audio_index, "AUDIO_ROWS", None)
        _AUDIO_INDEX = dict(rows) if isinstance(rows, dict) else {}
    except Exception:                      # noqa: BLE001 - 索引缺失不能拖垮启动
        _AUDIO_INDEX = {}
    return _AUDIO_INDEX


# 每条音频 .dat 一把锁：客户端热更会开 20+ 连接，同一条 .dat 被并发请求时
# 若都去生成会争用临时文件/替换目标（Windows 上 os.replace 抛 WinError 32/5）。
# 锁只覆盖「校验/生成/原子替换/取最终路径」，不覆盖向 socket 写出。
_AUDIO_DAT_LOCKS = {}
_AUDIO_DAT_LOCKS_GUARD = threading.Lock()


def _audio_dat_lock(name):
    with _AUDIO_DAT_LOCKS_GUARD:
        lock = _AUDIO_DAT_LOCKS.get(name)
        if lock is None:
            lock = threading.Lock()
            _AUDIO_DAT_LOCKS[name] = lock
        return lock

# 重复资源去重后的别名表：{被删掉的文件名: 保留的文件名}。
#
# 为什么需要它：目录里有大量「同内容、不同资源名」的副本（实测 1,055 组 /
# 2.9 GB）。删掉副本后，客户端若还用被删的那个名字来请求，内容名兜底救不
# 回来 —— 两个名字的内容名后缀本身就不一样（如 ...2023Spring 与
# ...2023SpringEvent），`endswith(key)` 匹配不到保留的那份。所以去重时把
# 映射落盘，lookup 时先查它，行为与删除前完全一致。
DEDUP_ALIAS_FILE = os.path.join(CDN_DIR, "android_dedup.json")
_DEDUP_ALIAS = {}


def load_dedup_alias():
    global _DEDUP_ALIAS
    try:
        with open(DEDUP_ALIAS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        _DEDUP_ALIAS = {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError, AttributeError):
        _DEDUP_ALIAS = {}



def _norm_key(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def load_content_keys():
    global _CONTENT_KEYS
    try:
        with open(ANDROID_KEYS_FILE, encoding="utf-8") as f:
            keys = json.load(f)
        _CONTENT_KEYS = sorted(keys, key=len, reverse=True)
    except (OSError, ValueError):
        _CONTENT_KEYS = []


def refresh_android_index():
    global _ANDROID_STAMP, _ANDROID_FILES, _ANDROID_KEYS
    try:
        st = os.stat(ANDROID_DIR)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if stamp == _ANDROID_STAMP:
        return
    with _ANDROID_INDEX_LOCK:
        # 等锁期间可能已有别的线程完成同版本扫描；进来的线程不得重建。
        try:
            st = os.stat(ANDROID_DIR)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp == _ANDROID_STAMP:
            return
        files = {}
        keys = []
        if os.path.isdir(ANDROID_DIR):
            with os.scandir(ANDROID_DIR) as it:
                for entry in it:
                    if not entry.is_file():
                        continue
                    name = entry.name
                    files[name] = entry.path
                    # .dat 是服务端按需生成的派生包（大小通常与任何 .ab 都不同），
                    # 只参与精确名查找，不进内容名兜底表：否则 .ab 请求的
                    # endswith 兜底可能误命中 <resname>.dat。
                    if name.endswith(".dat") or name.endswith(".part"):
                        continue
                    key = _norm_key(name[:-3] if name.endswith(".ab") else name)
                    keys.append((key, name))
        # 原子发布完整快照；旧读者持有的旧 dict 仍保持完整可读。
        _ANDROID_FILES = files
        _ANDROID_KEYS = keys
        _ANDROID_STAMP = stamp


def lookup_android(name):
    """精确名 -> 去重别名 -> 内容名兜底（返回 (路径, 是否间接命中)）。"""
    full = _ANDROID_FILES.get(name)
    if full is not None:
        return full, False
    keep = _DEDUP_ALIAS.get(name)
    if keep is not None:
        path = _ANDROID_FILES.get(keep)
        if path is not None:          # 资源被重新拉回来后别名会指向不存在的
            return path, True         # 文件，这种情况退回后面的兜底
    req = _norm_key(name[:-3] if name.endswith(".ab") else name)
    for key in _CONTENT_KEYS:                 # 长 -> 短，取最长匹配
        if len(key) >= 6 and req.endswith(key):
            hits = [fn for k, fn in _ANDROID_KEYS if k.endswith(key)]
            if len(hits) == 1:
                return _ANDROID_FILES[hits[0]], True
            # 同名多份（清单命名 32hex 前缀 / 客户端命名 62 字符前缀）：
            # 大小全等 => 同一 bundle，任取；否则宁可 404 也不喂错包。
            if len(hits) > 1:
                try:
                    sizes = {os.path.getsize(_ANDROID_FILES[fn]) for fn in hits}
                except OSError:
                    sizes = None
                if sizes is not None and len(sizes) == 1:
                    return _ANDROID_FILES[hits[0]], True
            return None, False
    return None, False


def refresh_cdn_index():
    _CDN_FILES.clear()
    with os.scandir(CDN_DIR) as it:
        for entry in it:
            if entry.is_file():
                _CDN_FILES[entry.name] = entry.path


# ---------------------------------------------------------------- 重复资源去重
# 目录里有大量「内容完全相同、资源名不同」的副本（清单命名 32hex 前缀 /
# 客户端命名 62 字符前缀，两者内容名后缀也不一样）。删重复副本能给设备腾
# 空间，但客户端仍可能用被删的那个名字来请求 —— 内容名兜底救不回来（后缀
# 不同，endswith 匹配不上），所以删除必须配一张别名表，见 lookup_android。
#
# 扫描要读几 GB 算 sha256，HTTP 请求扛不住（默认读超时 60s），所以放后台
# 线程跑，进度写文件、界面轮询；计划先落盘，确认后再执行删除。
#
# 路径一律取自 os.scandir 的 entry.path，不拿名字去拼 —— 别名表虽然只由
# 本程序生成，也不能当场名来源。
DEDUP_PLAN_FILE = os.path.join(CDN_DIR, "android_dedup.plan.json")
DEDUP_PROGRESS_FILE = os.path.join(CDN_DIR, "android_dedup.progress.json")
_DEDUP_LOCK = threading.Lock()
_DEDUP_RUNNING = [False]


def _android_entries():
    """{文件名: 绝对路径}，只收 android3060 顶层的普通文件。

    跳过 <resname>.dat / *.part：它们是服务端按需生成的派生包（见
    _serve_audio_dat），不是可直接下发的原始资源，去重/删除不应碰。
    """
    out = {}
    with os.scandir(ANDROID_DIR) as it:
        for entry in it:
            if not entry.is_file():
                continue
            if entry.name.endswith(".dat") or entry.name.endswith(".part"):
                continue
            out[entry.name] = entry.path
    return out


def _dedup_write_progress(**fields):
    payload = {"ts": int(time.time())}
    payload.update(fields)
    try:
        tmp = DEDUP_PROGRESS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, DEDUP_PROGRESS_FILE)
    except OSError:
        pass


def _sha256_file(path, tick=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(1 << 20)
            if not block:
                break
            h.update(block)
            if tick is not None:
                tick(len(block))
    return h.hexdigest()


def _dedup_scan():
    """按尺寸分组、只对同尺寸的算 sha256。返回 (groups, 文件数, 待读字节)。"""
    entries = _android_entries()
    by_size = {}
    for name, path in entries.items():
        by_size.setdefault(os.path.getsize(path), []).append(name)
    cand = [(s, ns) for s, ns in by_size.items() if len(ns) > 1]
    cand.sort(reverse=True)
    total = sum(s * len(ns) for s, ns in cand)

    done = [0]
    last = [0.0]

    def progress(label, _total=total):
        now = time.time()
        if now - last[0] < 0.5:
            return
        last[0] = now
        _dedup_write_progress(phase="scan", label=label,
                              done=done[0], total=_total)

    _dedup_write_progress(phase="scan", label="比对同尺寸资源",
                          done=0, total=total)
    groups = []
    for _size, ns in cand:
        by_hash = {}
        for name in ns:
            def tick(nbytes):
                done[0] += nbytes
                progress("计算内容指纹")
            sha = _sha256_file(entries[name], tick)
            by_hash.setdefault(sha, []).append(name)
        for sha, same in by_hash.items():
            if len(same) > 1:
                groups.append((os.path.getsize(entries[same[0]]), sha,
                               sorted(same)))
    return groups, len(entries), total


def _dedup_plan(groups):
    """每组留第一个，其余进别名表。返回 (alias, freed)。"""
    alias = {}
    freed = 0
    for size, _sha, ns in groups:
        keep = ns[0]
        for name in ns[1:]:
            alias[name] = keep
            freed += size
    return alias, freed


def admin_android_dedup_scan():
    """后台扫描；已在跑时直接返回 False。"""
    with _DEDUP_LOCK:
        if _DEDUP_RUNNING[0]:
            return False
        _DEDUP_RUNNING[0] = True

    def worker():
        try:
            groups, total_files, _ = _dedup_scan()
            alias, freed = _dedup_plan(groups)
            plan = {"groups": len(groups), "files": len(alias),
                    "freed": freed, "ts": int(time.time()),
                    "alias": alias}
            tmp = DEDUP_PLAN_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(plan, f, ensure_ascii=False)
            os.replace(tmp, DEDUP_PLAN_FILE)
            _dedup_write_progress(phase="scanned", label="扫描完成",
                                  done=total_files, total=total_files,
                                  groups=len(groups), files=len(alias),
                                  freed=freed)
            logline("   去重扫描：%d 组 / %d 个副本 / 可省 %.2f GB"
                    % (len(groups), len(alias), freed / 2 ** 30))
        except Exception as e:                       # noqa: BLE001
            logline("!! 去重扫描失败\n" + traceback.format_exc())
            _dedup_write_progress(phase="error", label="扫描失败",
                                  error=str(e))
        finally:
            with _DEDUP_LOCK:
                _DEDUP_RUNNING[0] = False

    threading.Thread(target=worker, name="gf-dedup", daemon=True).start()
    return True


def _resolve_alias(alias, name, limit=8):
    """别名可能成链（A->B->C），一路解析到底。"""
    seen = set()
    while name in alias and name not in seen and limit > 0:
        seen.add(name)
        name = alias[name]
        limit -= 1
    return name


def admin_android_dedup_apply():
    """按计划删重复副本，合并别名表。返回 {removed, freed, errors}。"""
    global _ANDROID_STAMP
    try:
        with open(DEDUP_PLAN_FILE, encoding="utf-8") as f:
            plan = json.load(f)
    except (OSError, ValueError):
        raise AdminError("没有扫描结果，请先点「清理重复资源」")
    alias = plan.get("alias") or {}
    if not alias:
        return {"removed": 0, "freed": 0, "errors": 0, "groups": 0}

    entries = _android_entries()
    removed = freed = errors = 0
    for name, keep in sorted(alias.items()):
        src = entries.get(name)
        dst = entries.get(keep)
        if src is None or dst is None:      # 名字不是本目录里的真实条目
            errors += 1
            continue
        try:
            size = os.path.getsize(src)
            os.remove(src)
            removed += 1
            freed += size
        except OSError as e:
            errors += 1
            logline("!! 去重删除失败 %s: %s" % (name[-40:], e))

    # 合并旧别名：被删的文件可能之前也当过保留者，要重新指向真实存在的文件
    merged = {}
    try:
        with open(DEDUP_ALIAS_FILE, encoding="utf-8") as f:
            old = json.load(f)
        for k, v in old.items():
            target = _resolve_alias(old, v)
            if target in entries:
                merged[k] = target
    except (OSError, ValueError, AttributeError):
        pass
    merged.update(alias)

    try:
        tmp = DEDUP_ALIAS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False)
        os.replace(tmp, DEDUP_ALIAS_FILE)
    except OSError as e:
        raise AdminError("别名表写不进去：%s" % e)

    _ANDROID_STAMP = None
    load_dedup_alias()
    refresh_android_index()
    _dedup_write_progress(phase="applied", label="清理完成",
                          done=removed, total=removed,
                          freed=freed, errors=errors)
    try:
        os.remove(DEDUP_PLAN_FILE)
    except OSError:
        pass
    logline("   去重完成：删 %d 个副本 / 省 %.2f GB / 失败 %d"
            % (removed, freed / 2 ** 30, errors))
    return {"removed": removed, "freed": freed, "errors": errors,
            "groups": plan.get("groups", 0)}



# 咖啡厅漫画白名单：请求相对路径 "1/01.jpg" -> 本地绝对路径。
# 由目录枚举生成（key 来自磁盘，不来自请求），请求里的路径只用于查表。
COMIC_DIR = os.path.join(CDN_DIR, "comic")
_COMIC_FILES = {}


def refresh_comic_index():
    _COMIC_FILES.clear()
    if not os.path.isdir(COMIC_DIR):
        return
    for root, _dirs, files in os.walk(COMIC_DIR):
        for name in files:
            if not name.lower().endswith((".jpg", ".jpeg", ".png")):
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, COMIC_DIR).replace(os.sep, "/")
            _COMIC_FILES[rel] = full


def logline(s):
    with _log_lock:
        print(s, flush=True)
        with open(REQUEST_LOG, "a", encoding="utf-8") as f:
            f.write(s + "\n")


def log_crash(plain):
    """crashLog 的完整上下文落盘（requests.log 里只留 160 字节摘要）。"""
    if not plain:
        return
    try:
        ctx = json.loads(plain.decode("utf-8", "replace")).get("context", "")
    except ValueError:
        ctx = plain.decode("utf-8", "replace")
    with _log_lock:
        with open(CRASH_LOG, "a", encoding="utf-8") as f:
            f.write("[%s]\n%s\n%s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), ctx, "-" * 60))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "gfserver/0.1"

    # ---------- 基础设施 ----------
    def _read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        return self.rfile.read(n) if n > 0 else b""

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _admin_send_file(self, full, ctype, rng, extra=None):
        """分块（64KB）流式输出文件，避免把大文件整份读进内存。"""
        with open(full, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if rng is None:
                code, start, length = 200, 0, size
                headers = {"Accept-Ranges": "bytes"}
            else:
                start, end = rng
                start = min(start, size)
                end = min(end, size - 1)
                code, length = 206, max(0, end - start + 1)
                headers = {"Accept-Ranges": "bytes",
                           "Content-Range": "bytes %d-%d/%d"
                           % (start, end, size)}
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Connection", "close")
            self.send_header("Cache-Control", "no-store")
            for k, v in headers.items():
                self.send_header(k, v)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _route(self, method):
        try:
            self._do_route(method)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            logline("!! handler error\n" + traceback.format_exc())
            try:
                self._send(500, json.dumps({"Err_No": "-1", "Err_Msg": "gfserver internal"}))
            except Exception:
                pass

    def _do_route(self, method):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        # 改包后的客户端直接连 127.0.0.1，URL 里多了一段 /moltxxxxxx/ 前缀
        # （等长替换腾出来的填充位，见 .tmp/host127/patch_hosts.py）。
        # 服务端把这一段剥掉再路由，后面的规则一条都不用改。
        _seg = path.split("/", 2)
        if len(_seg) >= 2 and _seg[1].startswith("molt"):
            path = "/" + (_seg[2] if len(_seg) > 2 else "")
        # 在读取和打印请求正文之前校验管理接口，避免超限请求进入通用读入流程。
        if path == "/admin" or path.startswith("/admin/"):
            return self.serve_admin(method, path)
        qs = urllib.parse.parse_qs(parsed.query)
        body = self._read_body() if method == "POST" else b""
        form = urllib.parse.parse_qs(body.decode("utf-8", "replace")) if body else {}
        logline("%s %s http://%s%s  body=%dB [local=%s tls=%s]" % (
            method, host, host, self.path, len(body),
            self.connection.getsockname()[1], isinstance(self.connection, ssl.SSLSocket)))
        if body:
            logline("   body: %s" % urllib.parse.unquote_plus(
                body[:8192].decode("utf-8", "replace")))

        # newserverList 的查询参数实际走 POST body（实测），query 形式也保留兼容
        a_vals = (qs.get("a") or []) + (form.get("a") or [])
        c_vals = (qs.get("c") or []) + (form.get("c") or [])
        if path.startswith("/image/"):
            return self.serve_cdn_file(path)
        if path.startswith("/cartoon/"):
            # 首页横幅（M4 遗留 404）：cdn 目录里已有同名 png，按 basename 直出
            return self.serve_cdn_file(path)
        if path.startswith("/activity/"):
            # 限时活动横幅：客户端按 STC carnival_info.banner 拼 /activity/<banner>，
            # 真件已从官方 CDN 取回放 data/cdn/（同名直出，缺件才 404）。
            return self.serve_cdn_file(path)
        if path.startswith("/manual/"):
            # 格里芬入职手册的教程图：客户端按 STC 5076 图名拼
            # /manual/<hash>_draw_<id>.jpg 按需下载（点一页下一次）。图从官方
            # CDN 取回后平铺在 data/cdn/ 顶层，同名直出，缺件才 404。
            return self.serve_cdn_file(path)
        if path.startswith("/notice/"):
            # 系统公告：客户端用 UniWebView 打开版本闸门 XML 里的 <urlSystemNotice>
            # （HomeEventController.LoadSytemNoticeWebview → ShowUrlMessage::OpenWindows
            # → UniWebView::Load，2026-10-10 反汇编实证）。页面放 content/notice/，
            # 只按 basename 查表（不拼磁盘路径）。
            return self.serve_notice(path)
        if path.startswith("/battlepass/"):
            # 前线协议横幅：STC 5187 列 1 = "BattlePass_Ongoing_1.png;..._2.png"，
            # 客户端按 /battlepass/<name> 取。两张 Ongoing 已从官方 CDN 取回
            # （41 以后的占位赛季用的就是它们），同名直出。
            return self.serve_cdn_file(path)
        if path.startswith("/gasha/"):
            # 宿舍采购横幅/海报：池行 banner/preview 是文件名，客户端按
            # <cdn>/gasha/<name> 取（与 battlepass 同一条下载链路，见
            # handlers.GASHA_BANNER）。图是我们自己生成的，同名直出。
            return self.serve_cdn_file(path)
        if path.startswith("/comic/"):
            # 咖啡厅漫画柜：客户端按 <cdn>/comic/<chapter>/<page>.jpg 取
            # （Dorm/coffeeshop_unlock* 解锁后翻页，每页一次请求）。
            # 官方 CDN 仍在发真件，本地缓存 + 按需回源，见 serve_comic。
            return self.serve_comic(path)
        if path.startswith("/android3060/"):
            return self.serve_android_file(path)
        if path.startswith("/data/stc_") and path.endswith(".zip"):
            # STC 静态表包：客户端按 stc_<data_version><md5(data_version)>.zip 取名
            # （M5 实证）。data_version 见 data_version()；任何版本都回同一份
            # 当前包（tools/build_stc_5209.py 重建 5209 后写 stc_version.json）。
            return self.serve_cdn_file("/stc_package.zip")
        # 改包后的新 OSS 主机名与旧 aliyuncs 域名同样走 OSS 配置表路由
        # （2026-11-06：只认旧名时 oss-gfcn-beijing.molt213.top 的配置表请求落 404，
        #  客户端弹「数据配置获取失败 190110__102」）。
        # 2026-11-07：客户端改用 127.0.0.1 后 Host 头不再区分主机，只能按路径形态认——
        # OSS 只有「配置表 xxx.txt」和 /android/<file> 两类；不加这层限制的话
        # /index.php 也会被这条吞掉（newserverList 直接 404）。
        if ((host in ("gf-cn.oss-cn-beijing.aliyuncs.com",
                      "oss-gfcn-beijing.molt213.top",
                      "127.0.0.1"))
                and (path.startswith("/android/") or path.endswith(".txt"))):
            return self.serve_oss(path)
        if "newserverList" in a_vals and "game" in c_vals:
            return self.serve_serverlist()
        if path.startswith("/passport/"):
            return self.serve_passport(path, qs, body)
        if path.startswith("/index.php"):
            return self.serve_gateway(path, qs, body)
        logline("   -> 404 (unrouted)")
        self._send(404, "not found\n", "text/plain")

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def log_message(self, fmt, *args):  # 静默默认行，我们有自己的日志
        pass

    def date_time_string(self, timestamp=None):
        """HTTP Date 头与 /Index/version 的 now 同源。

        GF_CLIENT_NOW（测试钩子，默认关闭）设置时 Date 头也平移到测试时刻，
        与客户端 GetCurrentTimeStamp 派生出的服务端时钟一致；未设置时走
        BaseHTTPRequestHandler 的标准真实时间（timestamp=None → time.time()）。
        """
        if timestamp is None and os.environ.get("GF_CLIENT_NOW"):
            timestamp = state.now()
        return super().date_time_string(timestamp)

    # ---------- 各端点 ----------
    # ---------- 商城管理页（仅回环） ----------
    def _admin_loopback_only(self):
        """只允许 127.0.0.1 / ::1 访问管理页；Host/Origin 也必须是本机名。

        手机上的 gfserver 绑 127.0.0.1:8080，浏览器打开 127.0.0.1 即可；
        10.0.2.2 过来的游戏客户端不在回环网段，会被这里挡掉。
        """
        try:
            ip = self.client_address[0]
        except (IndexError, TypeError):
            return False
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        if ip not in ("127.0.0.1", "::1"):
            return False
        host = self.headers.get("Host") or ""
        try:
            hn = (urllib.parse.urlsplit("//" + host).hostname or "").lower()
        except ValueError:
            return False
        if hn and hn not in ("127.0.0.1", "localhost", "::1"):
            return False
        origin = self.headers.get("Origin")
        if origin:
            try:
                oh = (urllib.parse.urlsplit(origin).hostname or "").lower()
            except ValueError:
                return False
            if oh not in ("127.0.0.1", "localhost", "::1"):
                return False
        return True

    def _admin_json(self, code, obj):
        return self._send(code, json.dumps(obj, ensure_ascii=False),
                          "application/json; charset=utf-8",
                          {"Cache-Control": "no-store"})

    def serve_admin(self, method, path):
        """管理接口：/admin 说明页 + /admin/api/*（全部仅回环）。"""
        if not self._admin_loopback_only():
            logline("   -> 403 admin denied from %s" % (self.client_address,))
            return self._admin_json(403, {"ok": False,
                                          "error": "admin 只允许本机回环访问"})
        limit = _ADMIN_JSON_LIMITS.get(path.rstrip("/"))
        if method == "POST" and limit is not None:
            if self.headers.get("X-GF-Admin") != "1":
                return self._admin_json(403, {"ok": False, "error": "缺少管理请求头"})
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                return self._admin_json(415, {"ok": False, "error": "需要 application/json"})
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = 0
            if size <= 0 or self.headers.get("Transfer-Encoding"):
                return self._admin_json(400, {"ok": False, "error": "无效请求长度"})
            if size > limit:
                return self._admin_json(413, {"ok": False, "error": "请求体过大"})
            body = self.rfile.read(size)
            if len(body) != size:
                return self._admin_json(400, {"ok": False, "error": "请求体不完整"})
            try:
                req = _admin_json_body(body)
            except AdminError as exc:
                return self._admin_json(400, {"ok": False, "error": str(exc)})
        else:
            body = self._read_body() if method == "POST" else b""
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if path in ("/admin/rate", "/admin/rate/", "/admin/api/outfit-rate"):
            from handlers_impl import social as procurement
            if path == "/admin/api/outfit-rate":
                if method == "GET":
                    return self._admin_json(200, {"ok": True, "percent": procurement.outfit_rate_bp()/100})
                if (method != "POST" or self.headers.get("X-GF-Rate") != "1"
                    or self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json"
                    or len(body) > 128):
                    return self._admin_json(400, {"ok": False})
                try:
                    bp = procurement.save_outfit_rate(json.loads(body)["percent"])
                except (ValueError, TypeError, KeyError):
                    return self._admin_json(400, {"ok": False})
                except OSError:
                    return self._admin_json(500, {"ok": False})
                return self._admin_json(200, {"ok": True, "percent": bp/100})
            if method != "GET":
                return self._admin_json(405, {"ok": False})
            html = OUTFIT_RATE_HTML.replace("@RATE@", "%g" % (procurement.outfit_rate_bp()/100))
            return self._send(200, html, "text/html; charset=utf-8",
                              {"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                               "Referrer-Policy": "no-referrer"})
        if path in ("/admin/api/login-bg", "/admin/api/login-bg/"):
            import login_bg
            if method == "GET":
                return self._admin_json(200, {
                    "ok": True,
                    "selected": login_bg.selected_item(),
                    "items": login_bg.catalog(),
                })
            if method != "POST":
                return self._admin_json(405, {"ok": False})
            try:
                chosen = login_bg.set_selected(req.get("id", login_bg.DEFAULT_ID))
                refresh_cdn_index()
            except (ValueError, TypeError, KeyError) as exc:
                return self._admin_json(400, {"ok": False, "error": str(exc)})
            except OSError as exc:
                return self._admin_json(500, {"ok": False, "error": str(exc)})
            return self._admin_json(200, {"ok": True, "selected": chosen})
        if path in ("/admin/api/events", "/admin/api/events/"):
            import event_control
            if method == "GET":
                return self._admin_json(200, {
                    "ok": True,
                    "state": event_control.load_state(),
                    "overrides": event_control.active_override_count(),
                    "data_version": data_version(),
                })
            if method != "POST":
                return self._admin_json(405, {"ok": False})
            try:
                if req.get("reset"):
                    res = event_control.reset_all(rebuild=True)
                else:
                    res = event_control.save_state(
                        req.get("state", req), rebuild=True,
                        force=bool(req.get("force")))
            except (ValueError, TypeError, KeyError) as exc:
                return self._admin_json(400, {"ok": False, "error": str(exc)})
            except OSError as exc:
                return self._admin_json(500, {"ok": False, "error": str(exc)})
            return self._admin_json(200, {"ok": True, **res})
        if path in ("/admin/api/events/grant-token", "/admin/api/events/grant-token/"):
            import event_control
            if method != "POST":
                return self._admin_json(405, {"ok": False})
            try:
                res = event_control.grant_shop_currency(req["item_id"], req.get("num"))
            except (ValueError, TypeError, KeyError) as exc:
                return self._admin_json(400, {"ok": False, "error": str(exc)})
            except OSError as exc:
                return self._admin_json(500, {"ok": False, "error": str(exc)})
            return self._admin_json(200, {"ok": True, **res})
        if path in ("/admin/api/events/win-stage", "/admin/api/events/win-stage/"):
            if method != "POST":
                return self._admin_json(405, {"ok": False})
            try:
                from handlers_impl import battle_settle as bs
                from handlers_impl.common import _item_num
                _BATTLE = bs._BATTLE
                mid = int(req.get("mission_id") or _BATTLE.get("mission_id")
                          or _BATTLE.get("deploy_mission_id") or 0)
                if mid <= 0:
                    return self._admin_json(400, {"ok": False, "error": "当前未进入关卡且未传 mission_id"})
                ctx = {"turn": max(1, int(_BATTLE.get("turn") or 1)), "reason": "admin_win", "win_type_ids": [1]}
                payload = bs._settle_mission_win(mid, ctx, endpoint="admin/win-stage")
                import event_control
                mrow = bs._mission_row(mid)
                camp = bs._mi_int(mrow, "campaign", 0) if mrow else 0
                drops = event_control.stage_clear_tokens(camp)
                d_now = state.load()
                bals = {str(iid): _item_num(d_now, iid) for iid, _ in drops}
                return self._admin_json(200, {
                    "ok": True, "mission_id": mid, "campaign": camp,
                    "drops": drops, "balances": bals,
                    "rank": payload.get("rank"),
                })
            except (TypeError, ValueError) as exc:
                return self._admin_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                logline("!! admin win-stage error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": str(exc)})
        if path in ("/admin", "/admin/"):
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            return self._send(200, ADMIN_HOME_HTML,
                              "text/html; charset=utf-8",
                              {"Cache-Control": "no-store"})
        if path == "/admin/api/state":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                data = admin_mall_state()
            except Exception:
                logline("!! admin state error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin state pages=%d items=%d"
                    % (len(data.get("pages") or []),
                       len(data.get("items") or [])))
            return self._admin_json(200, data)
        if path == "/admin/api/apply":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            if len(body) > 5 * 1024 * 1024:
                return self._admin_json(413, {"ok": False, "error": "body 过大"})
            try:
                req = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._admin_json(400, {"ok": False,
                                              "error": "请求不是合法 JSON"})
            if not isinstance(req, dict):
                return self._admin_json(400, {"ok": False,
                                              "error": "请求必须是对象"})
            try:
                res = admin_mall_apply(req.get("keep"),
                                       force=req.get("force") is True,
                                       dry_run=req.get("dry_run") is True)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin apply error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin apply rows=%d" % res.get("rows", 0))
            return self._admin_json(200, res)
        if path == "/admin/api/restore":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                res = admin_mall_restore()
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin restore error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin restore rows=%d" % res.get("rows", 0))
            return self._admin_json(200, res)
        if path == "/admin/api/undo":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                res = admin_mall_undo()
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin undo error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin undo rows=%d" % res.get("rows", 0))
            return self._admin_json(200, res)
        if path == "/admin/api/player":
            if method == "GET":
                try:
                    data = _admin_player_read()
                except Exception:
                    logline("!! admin player read error\n"
                            + traceback.format_exc())
                    return self._admin_json(500, {"ok": False,
                                                  "error": "内部错误"})
                logline("   -> 200 admin player uid=%s" % data.get("uid"))
                return self._admin_json(200, data)
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                res = _admin_player_write(req)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin player write error\n"
                        + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin player apply %s"
                    % sorted(res.get("changed") or {}))
            return self._admin_json(200, res)
        if path == "/admin/api/resources":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                norm, entries = _admin_dir_entries(_admin_q(qs, "dir"))
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin resources error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin resources dir=%r entries=%d"
                    % (norm, len(entries)))
            return self._admin_json(200, {"ok": True, "dir": norm,
                                          "entries": entries})
        if path == "/admin/api/resource":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                full, norm = _admin_sandbox_path(_admin_q(qs, "path"))
                if not os.path.isfile(full):
                    raise AdminError("文件不存在: %s" % norm)
                size = os.path.getsize(full)
                rng = _admin_parse_range(self.headers.get("Range"), size)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except OSError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            logline("   -> 200 admin resource %s (%dB%s)"
                    % (norm, size, "" if rng is None else ", range"))
            try:
                return self._admin_send_file(full, _admin_content_type(norm),
                                             rng)
            except (BrokenPipeError, ConnectionResetError):
                raise
            except OSError as e:
                logline("!! admin resource read error: %s" % e)
                return self._admin_json(500, {"ok": False, "error": "读取失败"})
        if path == "/admin/api/resource/upload":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            if len(body) > _ADMIN_UPLOAD_MAX:
                return self._admin_json(413, {"ok": False,
                                              "error": "文件超过 64MB"})
            try:
                res = _admin_upload_file(_admin_q(qs, "path"), body)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin upload error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin upload %s (%dB)"
                    % (res.get("path"), res.get("bytes")))
            return self._admin_json(200, res)
        if path == "/admin/api/resource/delete":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                res = _admin_delete_file(req.get("path"))
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin delete error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin delete -> %s" % res.get("moved_to"))
            return self._admin_json(200, res)
        if path == "/admin/api/dedup":
            if method == "GET":
                try:
                    with open(DEDUP_PROGRESS_FILE, encoding="utf-8") as f:
                        return self._admin_json(200, json.load(f))
                except (OSError, ValueError):
                    return self._admin_json(200, {"phase": "idle"})
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                action = str(req.get("action") or "scan").lower()
                if action == "apply":
                    res = admin_android_dedup_apply()
                    logline("   -> 200 admin dedup apply removed=%d freed=%d"
                            % (res["removed"], res["freed"]))
                    return self._admin_json(200, dict(res, ok=True))
                if action == "scan":
                    started = admin_android_dedup_scan()
                    return self._admin_json(200, {"ok": True,
                                                  "started": started})
                return self._admin_json(400, {"ok": False,
                                              "error": "未知操作：%s" % action})
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin dedup error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
        if path == "/admin/api/saves":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                data = {"ok": True, "current": _admin_save_current(),
                        "backups": _admin_save_backups()}
            except Exception:
                logline("!! admin saves error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin saves backups=%d"
                    % len(data["backups"]))
            return self._admin_json(200, data)
        if path == "/admin/api/save/restore":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                res = _admin_restore_save(req.get("stamp"))
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin save restore error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin save restore stamp=%s files=%d"
                    % (res.get("backup_stamp"),
                       len(res.get("restored") or [])))
            return self._admin_json(200, res)
        if path == "/admin/api/save/export":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                name, payload, included = _admin_export_zip()
            except Exception:
                logline("!! admin save export error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin save export %s (%dB, %d files)"
                    % (name, len(payload), len(included)))
            return self._send(200, payload, "application/zip",
                              {"Content-Disposition":
                               'attachment; filename="%s"' % name,
                               "Cache-Control": "no-store"})
        if path == "/admin/api/slots":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                data = {"ok": True, "slots": _admin_list_slots()}
            except Exception:
                logline("!! admin slots error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin slots n=%d" % len(data["slots"]))
            return self._admin_json(200, data)
        if path == "/admin/api/slots/capture":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                name = req.get("name")
                with _ADMIN_LOCK:
                    res = _admin_capture_slot(name)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin slot capture error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin slot capture name=%s bytes=%d"
                    % (res.get("name"), res.get("bytes")))
            return self._admin_json(200, res)
        if path == "/admin/api/slots/apply":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                name = req.get("name")
                with _ADMIN_LOCK:
                    res = _admin_apply_slot(name)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin slot apply error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin slot apply name=%s files=%d backup=%s"
                    % (res.get("name"), len(res.get("applied") or []),
                       res.get("backup_stamp")))
            return self._admin_json(200, res)
        if path == "/admin/api/slots/delete":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                name = req.get("name")
                with _ADMIN_LOCK:
                    res = _admin_delete_slot(name)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin slot delete error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin slot delete name=%s" % res.get("name"))
            return self._admin_json(200, res)
        if path == "/admin/api/logs":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                items = _admin_log_items()
            except Exception:
                logline("!! admin logs error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            return self._admin_json(200, {"ok": True, "items": items})
        if path == "/admin/api/log/tail":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            name = _admin_q(qs, "name")
            try:
                want = int(_admin_q(qs, "lines", "200"))
            except (TypeError, ValueError):
                want = 200
            want = max(1, min(5000, want))
            try:
                full = _admin_log_path(name)
                lines = _admin_tail_lines(full, want)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except OSError as e:
                logline("!! admin log tail error: %s" % e)
                return self._admin_json(500, {"ok": False, "error": "读取失败"})
            logline("   -> 200 admin log tail %s lines=%d"
                    % (name, len(lines)))
            return self._admin_json(200, {"ok": True, "name": name,
                                          "lines": lines})
        if path == "/admin/api/log/clear":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
                res = _admin_clear_log(req.get("name"))
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            except Exception:
                logline("!! admin log clear error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin log clear %s" % res.get("name"))
            return self._admin_json(200, res)
        if path == "/admin/api/health":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                data = _admin_health()
            except Exception:
                logline("!! admin health error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            return self._admin_json(200, data)
        if path == "/admin/api/snapshots":
            if method != "GET":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                items = mall_store.list_snapshots()
            except Exception:
                logline("!! admin snapshots error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            return self._admin_json(200, {"ok": True, "items": items})
        if path == "/admin/api/snapshot/restore":
            if method != "POST":
                return self._admin_json(405, {"ok": False,
                                              "error": "method not allowed"})
            try:
                req = _admin_json_body(body)
            except AdminError as e:
                return self._admin_json(400, {"ok": False, "error": str(e)})
            name = req.get("name")
            try:
                rows = mall_store.load_snapshot(name)
            except Exception:
                logline("!! admin snapshot load error\n" + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            if rows is None:
                return self._admin_json(400, {"ok": False,
                                              "error": "快照不存在: %s" % name})
            if not isinstance(rows, list):
                return self._admin_json(400, {"ok": False,
                                              "error": "快照内容不是商品数组"})
            try:
                mall_store.snapshot("manual")
                mall_store.write_mall(rows)
            except Exception:
                logline("!! admin snapshot restore error\n"
                        + traceback.format_exc())
                return self._admin_json(500, {"ok": False, "error": "内部错误"})
            logline("   -> 200 admin snapshot restore %s rows=%d"
                    % (name, len(rows)))
            return self._admin_json(200, {"ok": True, "name": name,
                                          "rows": len(rows)})
        return self._admin_json(404, {"ok": False, "error": "not found"})

    def serve_cdn_file(self, path):
        """只服务白名单里的缓存文件；请求路径只做表查找，不拼磁盘路径。"""
        refresh_cdn_index()
        name = os.path.basename(path)
        full = _CDN_FILES.get(name)
        if full is None and path.startswith("/cartoon/"):
            # 加载屏四格漫画（/cartoon/<n>.jpg，1..19 缺 3）：真件已从官方
            # CDN 取回放 data/cdn/，这里只是缺号（如 3.jpg）的兜底占位。
            full = _CDN_FILES.get("background20220825.png")
            if full is not None:
                logline("   -> 200 cdn %s -> cartoon fallback (%dB)"
                        % (name, os.path.getsize(full)))
        if full is None:
            logline("   -> 404 cdn miss %s (not in whitelist)" % path)
            return self._send(404, "missing\n", "text/plain")
        with open(full, "rb") as f:
            data = f.read()
        if full.endswith(".png"):
            ctype = "image/png"
        elif full.endswith((".jpg", ".jpeg")):
            ctype = "image/jpeg"
        elif full.endswith(".zip"):
            ctype = "application/zip"
        else:
            ctype = "text/plain; charset=utf-8"
        logline("   -> 200 cdn %s (%dB)" % (name, len(data)))
        self._send(200, data, ctype)

    def serve_comic(self, path):
        """咖啡厅漫画柜：/comic/<chapter>/<page>.jpg。

        真件已从官方 CDN 批量取回（data/cdn/comic/<chapter>/<page>.jpg，
        10 章 × 4 页）。和 serve_cdn_file 同口径：请求路径只用于查白名单表，
        不参与磁盘路径拼接。缺页（未解锁的新章节）回 404，客户端显示空槽。
        """
        refresh_comic_index()
        rel = urllib.parse.unquote(path[len("/comic/"):]).replace("\\", "/")
        rel = rel.lstrip("/")
        full = _COMIC_FILES.get(rel)
        if full is None or ".." in rel:
            logline("   -> 404 comic miss %s (not in whitelist)" % path)
            return self._send(404, "missing\n", "text/plain")
        with open(full, "rb") as f:
            data = f.read()
        ctype = "image/png" if full.lower().endswith(".png") else "image/jpeg"
        logline("   -> 200 comic %s (%dB)" % (rel, len(data)))
        self._send(200, data, ctype)

    def serve_notice(self, path):
        """系统公告页（UniWebView 打开）：server/content/notice/<name>。

        路径只取 basename 做白名单式查找，落点必须在本目录内；缺件回 index.html。
        """
        root = os.path.join(BASE, "content", "notice")
        name = os.path.basename(urllib.parse.unquote(path)) or "index.html"
        full = os.path.abspath(os.path.join(root, name))
        if os.path.dirname(full) != os.path.abspath(root) or not os.path.isfile(full):
            full = os.path.join(root, "index.html")
        with open(full, "rb") as f:
            data = f.read()
        logline("   -> 200 notice %s (%dB)" % (os.path.basename(full), len(data)))
        self._send(200, data, "text/html; charset=utf-8")

    def serve_android_file(self, path):
        """热更资源包 /android3060/<hash><name>.ab（M4：PC 资源重打包后放这里）。

        包名里可能有空格（如 `character_202505activity_ 1_spine`）：客户端会把
        它百分号编码成 `%20`，不先解码的话归一化后 `%20` 变成 `20`，键就再也
        匹配不上（实机 404 实证，2026-10-08）。

        另外：音频行（清单 bytes 里 fileInABC==0）的下载名是 <resname>.dat。
        res-v1 资源卷只含裸音频文件（没有 .dat），所以这里按需用
        audio_dat 的确定性配方由裸文件生成，保证新装/真机客户端也能拿到
        与清单 fileHashs[0]/sizeCompress 完全一致的 .dat（见
        _serve_audio_dat）。.dat 必须在精确名/别名/内容名兜底之前分支，
        否则 `.dat` 后缀会被内容名兜底误命中到别的包。
        """
        refresh_android_index()
        name = urllib.parse.unquote(os.path.basename(path))
        if name.endswith(".dat"):
            # .dat 一律由音频逻辑裁决（命中索引则校验/生成，不命中或索引缺失
            # 就 404）。绝不能落到下面的精确名查找：那会把目录里可能残留的
            # 旧配方 .dat 以 200 直接下发（摘要与清单不符 → 客户端反复重下）。
            _handled, resp = self._serve_audio_dat(name)
            if _handled:
                return resp
        full, via_suffix = lookup_android(name)
        if full is None:
            # 索引静默过期（目录 mtime 粒度问题）→ 强制重扫一次再查
            global _ANDROID_STAMP
            _ANDROID_STAMP = None
            refresh_android_index()
            full, via_suffix = lookup_android(name)
        if full is None:
            logline("   -> 404 android3060 miss %s" % name[-70:])
            return self._send(404, "missing\n", "text/plain")
        with open(full, "rb") as f:
            data = f.read()
        logline("   -> 200 android3060 %s%s (%dB)"
                % (name[-70:], " [suffix]" if via_suffix else "", len(data)))
        self._send(200, data, "application/octet-stream")

    def _serve_audio_dat(self, name):
        """音频 .dat 按需生成/校验。返回 (是否已处理, 响应)。

        name 是 basename（已 unquote，必然以 .dat 结尾）。命中索引的音频行：
          1. 目录里已有 <name> 且 size/sha1 与索引一致 → 直接 200；
          2. 否则用裸文件 <resname>（去重后的别名会先解析到真实保留者）按
             确定性配方生成、原子替换、再 200；
          3. 裸文件缺失/不符 → 404 + 日志。
        索引缺失或本行不在索引里 → 404：.dat 只可能是音频派生包，绝不把
        目录里残留的旧配方 .dat 当作 200 下发（那会让客户端摘要不符、反复
        重下）。并发请求同一 .dat 时用每名一把锁串行「校验/生成/替换」。
        """
        index = load_audio_index()
        resname = name[:-4]                  # 去掉 ".dat"
        meta = index.get(resname)
        if meta is None:
            logline("   -> 404 audio dat %s (%s)"
                    % (name[-70:],
                       "audio index unavailable" if not index
                       else "not an indexed audio row"))
            return True, self._send(404, "missing\n", "text/plain")
        file_name, size_orig, file_hash, dat_sha1, dat_size = meta
        with _audio_dat_lock(name):
            existing = _ANDROID_FILES.get(name)
            if existing is not None:
                try:
                    ok = (os.path.getsize(existing) == dat_size
                          and audio_dat.sha1_dashed_file(existing) == dat_sha1)
                except OSError:
                    ok = False
                if ok:
                    logline("   -> 200 audio dat %s (%dB, cached)"
                            % (name[-70:], dat_size))
                    return self._serve_local_file(existing, dat_size, "audio dat"
                                                   " %s (cached)" % name[-70:])
                logline("   -> audio dat %s stale (size/sha1 != index), "
                        "regenerate" % name[-70:])
            # 裸文件：去重可能删掉裸 resname、只留下同内容的保留者（别名表里
            # 指向它）。先按精确名取，取不到再解析别名，避免去重后永久 404。
            bare = _ANDROID_FILES.get(resname)
            if bare is None:
                keep = _DEDUP_ALIAS.get(resname)
                if keep is not None:
                    bare = _ANDROID_FILES.get(keep)
                    if bare is not None:
                        logline("   -> audio dat %s bare via dedup alias %s"
                                % (name[-70:], keep[-50:]))
            if bare is None:
                logline("   -> 404 audio dat %s (bare %s missing)"
                        % (name[-70:], resname[-50:]))
                return True, self._send(404, "missing\n", "text/plain")
            try:
                bare_size = os.path.getsize(bare)
                if (bare_size != size_orig
                        or audio_dat.sha1_dashed_file(bare) != file_hash):
                    logline("   -> 404 audio dat %s (bare size/sha1 != manifest:"
                            " %d/%s)" % (name[-70:], bare_size, file_hash[:11]))
                    return True, self._send(404, "missing\n", "text/plain")
                try:
                    gen_size, gen_sha = audio_dat.generate(
                        ANDROID_DIR, os.path.basename(bare), file_name,
                        size_orig, ANDROID_DIR, name)
                except OSError as exc:       # 并发下的 replace 竞争等，退避重试
                    logline("   -> audio dat %s generate OSError (%s), retry"
                            % (name[-70:], exc))
                    time.sleep(0.05)
                    gen_size, gen_sha = audio_dat.generate(
                        ANDROID_DIR, os.path.basename(bare), file_name,
                        size_orig, ANDROID_DIR, name)
                if (gen_size != dat_size) or (gen_sha != dat_sha1):
                    logline("   -> 500 audio dat %s (generated size/sha1 != "
                            "index: %d/%s != %d/%s)"
                            % (name[-70:], gen_size, gen_sha[:11], dat_size,
                               dat_sha1[:11]))
                    return True, self._send(500, "audio dat mismatch\n",
                                            "text/plain")
            except Exception as exc:         # noqa: BLE001 - 生成失败不得喂错字节
                logline("   -> 500 audio dat %s (generate failed: %s)"
                        % (name[-70:], exc))
                return True, self._send(500, "audio dat failed\n",
                                        "text/plain")
            target = os.path.join(ANDROID_DIR, name)
            with _ANDROID_INDEX_LOCK:
                _ANDROID_FILES[name] = target
        logline("   -> 200 audio dat %s (generated %dB from bare %s)"
                % (name[-70:], dat_size, resname[-40:]))
        return self._serve_local_file(target, dat_size, "audio dat %s"
                                      % name[-70:])

    def _serve_local_file(self, full, size, label):
        """流式下发本地文件（不整份读入内存），返回 (True, None)。

        音频 .dat 最大约 45 MB，客户端热更 20+ 并发；整块 f.read() 再写会让
        设备进程瞬时占用数百 MB。这里按 256 KB 分块直写 socket。
        """
        with open(full, "rb") as f:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Connection", "close")
            self.end_headers()
            remaining = size
            while remaining > 0:
                chunk = f.read(min(262144, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        return True, None

    def serve_oss(self, path):
        """OSS 配置表域名。配置表 URL 是哈希文件名（随 ab_version 变化，无法
        枚举），.txt 一律回本地重打包的 ResConfigLocal（AssetBundleDataObject
        五个下载清单清零 → 客户端 0 下载直进登录）；HomePage.txt 走缓存白名单。
        注意：文件内容是 UnityFS bundle，不是文本。"""
        name = path.rsplit("/", 1)[-1]
        if name == "HomePage.txt":
            fp = _CDN_FILES.get("HomePage.txt")
            if fp:
                with open(fp, "rb") as f:
                    data = f.read()
                logline("   -> 200 oss HomePage.txt (%dB)" % len(data))
                return self._send(200, data, "text/plain; charset=utf-8")
        if path.endswith(".txt"):
            fp = _CDN_FILES.get(MANIFEST_NAME)
            if fp:
                with open(fp, "rb") as f:
                    data = f.read()
                logline("   -> 200 oss config %s -> %s (%dB)"
                        % (name[:24], MANIFEST_NAME, len(data)))
                return self._send(200, data, "application/octet-stream")
        logline("   -> 404 oss %s" % path)
        self._send(404, "not found\n", "text/plain")

    def serve_serverlist(self):
        """transit 的 newserverList —— **XML** 格式（反汇编实证：
        <GetServerListHandle>d__19::MoveNext 用 XmlDocument + SelectSingleNode）。

        结构（实测）：DocumentElement 的子节点里，前 count-1 个是服务器条目，
        **最后一个节点是"版本闸门/公告"节点**（client_version、top_client_version、
        version_desc、platform、notice_url、update_start_time、update_end_time）。
        只给一个节点会让服务器列表为空 → 客户端后续 listServer[0] 越界。"""
        MY = PUBLIC_BASE
        srv_fields = [
            ("worldId", "1000"),
            ("addr", MY + "/index.php/1000"),
            # name 的 tag 字面量被反作弊加密，候选并列给上（值一致）
            ("name", "M4A1"),
            ("server_name", "M4A1"),
            ("serverName", "M4A1"),
            ("sname", "M4A1"),
            ("world_name", "M4A1"),
            ("worldName", "M4A1"),
            ("title", "M4A1"),
            ("nick", "M4A1"),
            ("nickname", "M4A1"),
            ("display_name", "M4A1"),
            ("desc", "M4A1"),
            # 反汇编实证：客户端用 Convert.ToBoolean(Convert.ToInt32(text)) 解析
            # ——必须是整数字符串（"True" 会 FormatException → 获取服务器列表失败框）
            ("recommended", "1"),
            ("condition", "0"),
            ("passport_addr", MY),
            ("paycenter_addr", MY),
            ("dcenter_addr", MY),
            ("report_addr", MY),
            ("transit_addr", MY + "/index.php"),
            ("heart_addr", MY),
            # ab_version 是**配置表文件名**的开关（客户端按 ab_version 取 OSS 配置表；
            # 2026-10-17 实测改成清单 resVison 后客户端弹「数据配置获取失败 190194__102」），
            # 不要把它和清单版本对齐。
            ("ab_version", "190110"),
            ("is_check", "0"),
            ("naive_switch", "0"),
            # 系统公告（UniWebView）：客户端拿这个 URL 开 WebView，空串 = 白板
            # （用户报「系统公告显示有误」，2026-10-10 实机复现 + 反汇编定案）。
            # 指向本机服务器上我们自己写的公告页（/notice/ 路由）。
            ("urlSystemNotice", MY + "/notice/index.html"),
            ("updateStartTime", ""),
            ("updateEndTime", ""),
            ("client_version", "0"),
            ("top_client_version", "0"),
            ("version_desc", ""),
            ("platform", ""),
            ("notice_url", MY + "/notice/index.html"),
            ("update_start_time", ""),
            ("update_end_time", ""),
        ]
        gate_fields = [
            ("client_version", "0"),   # 本地版本 >= 此值才放行；给 0 恒过（客户端静态版本可能解析为 0）
            ("top_client_version", "0"),
            ("version_desc", ""),
            ("platform", ""),
            ("notice_url", MY + "/notice/index.html"),
            ("update_start_time", ""),
            ("update_end_time", ""),
        ]
        body = '<?xml version="1.0" encoding="utf-8"?>\n<root>\n'
        for wid in ("1000", "1001"):
            body += "  <server>\n"
            for k, v in srv_fields:
                vv = wid if k == "worldId" else v
                body += "    <%s>%s</%s>\n" % (k, vv, k)
            body += "  </server>\n"
        body += "  <gate>\n"
        for k, v in gate_fields:
            body += "    <%s>%s</%s>\n" % (k, v, k)
        body += "  </gate>\n</root>\n"
        logline("   -> 200 newserverList (XML, 2 servers + gate node)")
        self._send(200, body, "text/xml; charset=utf-8")

    def serve_passport(self, path, qs, body):
        """MicaSDK 假登录：任意账号密码都发一套自造凭据（本地 uid）。"""
        form = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
        c = (form.get("c") or qs.get("c") or ["user"])[0]
        a = (form.get("a") or qs.get("a") or [""])[0]
        account = (form.get("user_account") or [""])[0]
        now = str(state.now())
        if a == "cnUserAgreement" or path.rstrip("/").endswith("cnUserAgreement"):
            # SDK 解析 user_protocol：逗号分隔，每个条目交给
            # UserAgreementModel.setUrl() —— 它直接 new URI(entry)。
            # 所以条目本身必须是一个合法 URI：带 '#' 的
            # "hash#false#url#title" 会在第二个 '#' 处抛 URISyntaxException
            # → valid=false → 协议页空转、登录活动随即自行关闭。
            # 给一个指向本地服务器的纯 URL，用户勾选并确认后 SDK 继续走登录。
            entry = PUBLIC_BASE + "/passport/agreement"
            logline("   -> 200 passport cnUserAgreement (1 local agreement entry)")
            return self._send(200, json.dumps(
                {"Err_No": "0", "Err_Msg": "", "user_protocol": entry}))
        if path.rstrip("/").endswith("agreement"):
            html = ("<!doctype html><html><head><meta charset='utf-8'>"
                    "<title>用户协议</title></head><body style='font-family:sans-serif;"
                    "padding:24px;line-height:1.8'><h2>用户协议（本地移植）</h2>"
                    "<p>本页面由本地移植服务端提供，仅用于本机研究。继续使用即表示同意"
                    "不将本服务用于任何商业或分发用途。</p></body></html>")
            logline("   -> 200 passport agreement page")
            return self._send(200, html, "text/html; charset=utf-8")
        if a == "login":
            uid = account_uid()
            resp = {"Err_No": "0", "Err_Msg": "",
                    "uid": uid,
                    "token": "loc" + now + "t" + account[:8],
                    "long_token": "locL" + now}
            logline("   -> 200 passport login user=%r uid=%s" % (account, uid))
            return self._send(200, json.dumps(resp))
        if path.rstrip("/").endswith(("cnLogin", "cnTokenRf")):
            # MicaSDK 账号登录 / 长令牌自动登录（JSON 体）。响应由 Gson 直接按
            # 字段名映射到 UserLoginBaseResultBean：open_id/token/long_token 等；
            # 没有 errorReport 字段 → analyseData 判定为成功。
            # 注意 is_guest/is_real 会被 Integer.parseInt —— 缺字段直接 NPE/崩溃
            # （cnTokenRf 曾在 UserModelService.HandlerUserLoginResultBean:132 崩过）。
            try:
                jb = json.loads(body.decode("utf-8", "replace") or "{}")
            except ValueError:
                jb = {}
            account = str(jb.get("account") or jb.get("long_token") or account or "")
            # open_id 随 uid 派生：uid 跟随存档后，getUidEnMicaQueue 拿这个
            # openid 来 issue_session，取回的就是存档 uid（见 _openid_for）。
            open_id = _openid_for(account_uid())
            resp = {
                "open_id": open_id,
                "token": "loc" + now + "t" + account[:8],
                "long_token": "locL" + now,
                "is_guest": "0",
                "is_real": "1",
                "is_adult": 1,
                "age": 20,
                "digital_bind": 0,
                "delete_status": 0,
                "delete_time": 0,
                "cancel_token": "",
                "pi": "",
                "guest_name": "",
            }
            logline("   -> 200 passport %s user=%r open_id=%s"
                    % (path.rsplit("/", 1)[-1], account, open_id))
            return self._send(200, json.dumps(resp))
        logline("   -> 200 passport generic c=%s a=%s (empty)" % (c, a))
        self._send(200, json.dumps({"Err_No": "0", "Err_Msg": ""}))

    def serve_gateway(self, path, qs, body):
        """游戏网关 /index.php/<wid>/<Ctl>/<Act>。版本闸门是明文 JSON（M3 实测
        样本）；其余动作 M2 才实现，先用网关原生错误格式回。"""
        parts = [p for p in path.split("/") if p]  # ['index.php', wid, Ctl, Act]
        form = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
        act = parts[-1] if len(parts) >= 3 else ""
        ctl = parts[1].lstrip("0123456789") if len(parts) >= 3 else ""
        if not ctl and len(parts) >= 4:
            # 两种 URL 形态都要认：
            #   安卓客户端  /index.php/1000<Ctl>/<Act>   → parts[1] 去数字即 Ctl
            #   PC 客户端    /index.php/1000/<Ctl>/<Act>  → parts[1] 是纯数字，
            #                lstrip 后为空，Ctl 在 parts[2]。以前不兜这一条，
            #                `Giftbox/open` 这类会退化成裸 key `open`，注册表里
            #                永远匹配不到。
            ctl = parts[2]
        key = "%s/%s" % (ctl, act) if ctl else act
        if act in ("version", "versionreq"):
            now = state.now()
            day = 86400
            midnight = now - (now + 8 * 3600) % day  # Asia/Shanghai 零点
            resp = {
                "now": str(now),
                "tomorrow_zero": str(midnight + day),
                "month_zero": str(midnight - 9 * 86400),
                "next_month_zero": str(midnight + 21 * 86400),
                "timezone": "Asia/Shanghai",
                "data_version": data_version(),
                "client_version": "30600",
                "ab_version": "190110",
                "is_kick": "0",
                "weekday": str((now + 8 * 3600) // day % 7),
                "authentication_url": "",
            }
            logline("   -> 200 gw %s (version gate, client_version=30600)" % act)
            return self._send(200, json.dumps(resp))
        if act == "getUidEnMicaQueue":
            # MicaSDK 登录成功后换游戏会话：明文表单 openid/sid →
            # 回 "#" + AuthCode 信封（固定密钥 yundoudou），载荷是 gzip 的
            # {"uid","sign","is_username_exist"}（SDKAdapter::RequestGetUIDWithTokenHandle 实证）。
            openid = (form.get("openid") or [""])[0]
            sid = (form.get("sid") or [""])[0]
            uid, sign = issue_session(openid)
            # is_username_exist=true 表示"老号"：客户端跳过起名流程直接进主数据。
            payload = json.dumps({"uid": uid, "sign": sign,
                                  "is_username_exist": True})
            body_out = "#" + gfcrypto.encode_json_text(payload, gfcrypto.QUEUE_KEY)
            logline("   -> 200 getUidEnMicaQueue openid=%r sid=%r -> uid=%s sign=%s…"
                    % (openid, sid[:16], uid, sign[:8]))
            return self._send(200, body_out)
        if key == "Index/index":
            # 主数据：请求 outdatacode = AuthCode(会话 sign)，响应同 sign 封 L1 JSON。
            # 注意必须带 ctl 判定：Battlepass/index 等也以 index 结尾，不能吃这条。
            uid = (form.get("uid") or [""])[0]
            sign = sign_of(uid)
            if not sign:
                logline("   -> 200 gw index 未知 uid=%r（无会话，回 error:0）" % uid)
                return self._send(200, "error:0|票据错误，请重新登录。\n",
                                  "text/plain")
            req = form.get("outdatacode", [""])[0]
            plain = gfcrypto.decode(req, sign) if req else b""
            logline("   -> 200 gw index uid=%s req=%r"
                    % (uid, plain[:200].decode("utf-8", "replace")))
            # 登录结算：到期的修复把生命补满（本地移植没有常驻定时器，见
            # handlers.settle_fixes）。没到期项时不写盘。
            settled = handlers.settle_fixes_now()
            if settled:
                logline("   -> 登录结算：到期修复补满 %d 件" % settled)
            # 电子脉冲（道具 604）按反应堆周期恢复，同样在登录时补算。
            imp = handlers.settle_impulse_now()
            if imp:
                logline("   -> 登录结算：电子脉冲 +%d" % imp)
            # 救助站可领养动物（outhouse_establish_info 的 build_tmp_data）：
            # 必须赶在 load_l1_text() 之前补，客户端就是从这里的 L1 原文读的。
            pets = handlers.settle_rescue_pets_now()
            if pets:
                logline("   -> 登录结算：救助站补可领养动物 %d 间" % pets)
            # 卡琳娜每日点击次数复位 + 格琳娜每日答谢邮件（北京时间 04:00 界）。
            # 必须赶在 load_l1_text() 之前：客户端就是从这里的 L1 原文读
            # kalina_with_user_info（click_num / send_mail_time），邮件行在
            # Index/home、Index/getMailList 里另有同样的结算入口。
            kd = handlers.settle_kalina_now()
            if kd:
                logline("   -> 登录结算：卡琳娜每日次数复位")
            dm = handlers.settle_daily_mail_now()
            if dm:
                logline("   -> 登录结算：格琳娜每日答谢邮件 +%d 封" % dm)
            # 到点的重装部队技能训练（F 组）：置等级 + 清 act。必须赶在
            # load_l1_text() 之前——客户端从这份 L1 原文读 squad_skill_act_info
            # 与 squad_with_user_info。
            sk = handlers.settle_squad_skill_now()
            if sk:
                logline("   -> 登录结算：技能训练到点结算 %d 条" % sk)
            # 情报中心时钟对齐（G 组）：user_record.last_datacell_change_time
            # 必须等于 item14/15 的 last_recover_time（客户端画条用前者）。
            dc = handlers.settle_datacell_now()
            if dc:
                logline("   -> 登录结算：情报中心时钟对齐")
            # 探索归来奖励（2026-10-14 验收修复）：已结束未结算的探索行 → 一封
            # 可领取的邮件（客户端从不请求 Index/getExploreMail，见 handlers 注释）。
            er = handlers.settle_explore_return_now()
            if er:
                logline("   -> 登录结算：探索归来奖励邮件 +%d 封" % er)
            # 人形特效道具补齐（特效页要列的是背包里的 type==7 道具）。
            ef = handlers.settle_effects_now()
            if ef:
                logline("   -> 登录结算：补人形特效道具 %d 件" % ef)
            # 模拟作战 mission 行播种（L1 官方 dump 缺 1301-1303/1501-1503，
            # 缺行客户端判 locked → 资料采样/云图回廊进不去）+ trial 两键
            # user_id 归一。必须赶在 load_l1_text() 之前——客户端就是从这份
            # L1 原文读 mission_with_user_info。
            sm = handlers.settle_simulation_missions_now()
            if sm:
                logline("   -> 登录结算：模拟作战播种/归一 %d 项" % sm)
            # 四基础资源每 3 分钟自然恢复（低于软上限时按 last_recover_time 补算）
            br = handlers.settle_base_resources_now()
            if any(br):
                logline("   -> 登录结算：四基础资源恢复 +%d/+%d/+%d/+%d" % br)
            # 主线/紧急/夜战已通关关卡自愈，补齐下一关和缺漏的首通赠枪邮件。
            mu = handlers.settle_mission_unlocks_now()
            if mu:
                logline("   -> 登录结算：主线解锁/首通邮件补齐 %d 项" % mu)
            # 新号模板的 mission-key 表不能为空；按静态钥匙定义补零值骨架，
            # 否则下一关 mission 行虽已解锁，客户端列表仍显示「情报未解锁」。
            mk = handlers.settle_mission_key_schema_now()
            if mk:
                logline("   -> 登录结算：新号补 mission-key 零值骨架 %d 项" % mk)
            # 人形编队预设槽键：旧代码按请求原键 gun1..gun5 落库，客户端
            # 重登后只认数字键 "1".."5"（预设显示为空）→ 一次性归一。
            gp = handlers.settle_gun_presets_now()
            if gp:
                logline("   -> 登录结算：人形预设槽键归一 %d 行" % gp)
            # 融合势能：item 603 按 last_recover_time/7200s 补到 6
            # （FUSION_BATTERY_CONTRACT §3.3；客户端顶栏直接读 603+10603）。
            bp = handlers.settle_sangvis_bp_now()
            if bp:
                logline("   -> 登录结算：融合势能 +%d" % bp)
            # 图鉴：把 gun_with_user_info 的 gun_id 补进 user_info.gun_collect
            # （曾经拥有口径；解决 1006/1008/20029 等历史缺口）。
            gc = handlers.settle_gun_collect_now()
            if gc:
                logline("   -> 登录结算：图鉴收集串补 %d 个 gun_id" % gc)
            # 黑卡页镜像：user_info.blackCardPieces/blackCardExchange ← 道具 54/43
            bc = handlers.settle_blackcard_mirror_now()
            if bc:
                logline("   -> 登录结算：黑卡碎片/黑卡镜像同步")
            # 载具实例字典键归一：L1 的 vehicle_with_user_info 旧键是 vehicle_id，
            # 客户端按实例 id 查 → 部署载具 NRE（见 handlers.settle_vehicle_info_now）。
            vi = handlers.settle_vehicle_info_now()
            if vi:
                logline("   -> 登录结算：载具实例键按 id 归一")
            # 回归活动数据初始化：官方导出存档实测 return_back_event=0
            # （r37 device_l1.json），且无 rt_* 运行时字段；登录结算时点亮
            # 标记并补齐 rt_*（见 handlers.settle_returnback_init_now）。
            # r42 第 1 轮实机修复：不点亮则 CheckReturnRed 不亮黄三角、
            # 主界面无回归入口；userInfo 的 start/end 也会停在 0。
            rb = handlers.settle_returnback_init_now()
            if rb:
                logline("   -> 登录结算：回归活动初始化/状态修复")
            # 制造状态对账：导入官方存档只带 develop_*_act_info，
            # _*_build_pending 被导出清洗掉了 → 「领取全部」会把 act 里的
            # 记录当成品白送。这里把 act 的产物 id 单向补进 pending，并把
            # outhouse 101/102 的 build_num/build_starttime 对齐 act 条数
            # （见 handlers.settle_develop_reconcile）。必须赶在 load_l1_text()
            # 之前：客户端从这份 L1 原文读制造状态。
            dr = handlers.settle_develop_reconcile_now()
            if dr:
                logline("   -> 登录结算：制造 act/pending 对账 %d 处" % dr)
            text = load_l1_text()
            if text is None:
                logline("   !! content/player/l1.json 缺失，回 error:0")
                return self._send(200, "error:0|L1 数据缺失。\n", "text/plain")
            try:
                import event_control
                text = event_control.patch_l1_for_response(text, now=state.now())
                from handlers_impl.sangvis import prepare_wish_login
                text = prepare_wish_login(text, state.now())
            except Exception:
                logline("   !! event_control overlay failed\n" + traceback.format_exc()[-500:])
            try:
                from handlers_impl.index import prepare_adjutant_login
                text = prepare_adjutant_login(text)
            except Exception:
                logline("   !! adjutant overlay failed\n" + traceback.format_exc()[-500:])
            try:
                text = handlers.prepare_battlepass_login(text)
            except Exception:
                logline("   !! battlepass overlay failed\n" + traceback.format_exc()[-500:])
            try:
                from handlers_impl.index import prepare_attendance_login
                text = prepare_attendance_login(text)
            except Exception:
                logline("   !! attendance overlay failed\n" + traceback.format_exc()[-500:])
            body_out = "#" + gfcrypto.encode_json_text(text, sign)
            logline("   -> index 响应 L1 JSON %d 字节（信封 %d 字节）"
                    % (len(text), len(body_out)))
            return self._send(200, body_out)
        # 业务接口：Ctl/Act → handlers.py 注册表；未注册的回空对象信封兜底，
        # 保证客户端总能拿到结构正确的响应。
        uid = (form.get("uid") or [""])[0]
        sign = sign_of(uid)
        req_code = (form.get("outdatacode") or [""])[0]
        signcode = (form.get("signcode") or [""])[0]
        if sign and (req_code or signcode):
            # downloadSuccess 的 signcode 解出来就是会话 sign（客户端自证），
            # 其它接口是 outdatacode 信封。
            plain = gfcrypto.decode(req_code or signcode, sign)
            req_obj = {}
            if plain:
                try:
                    req_obj = json.loads(plain.decode("utf-8"))
                except ValueError:
                    req_obj = {}
            if key in ("Index/modName", "Friend/setIntro"):
                plain = b""  # 已解析为 req_obj，日志不保留昵称或签名。
            if act == "crashLog":
                log_crash(plain)
            elif plain and not key.startswith("Index/"):
                # 逆向下用：requests.log 只留 160 字节摘要，gw 业务请求全量
                # 落盘（battleFinish 结算请求 1KB+、编成类请求都在这里抓全）。
                with _log_lock:
                    with open(os.path.join(LOG_DIR, "mission_bodies.log"),
                              "a", encoding="utf-8") as f:
                        f.write("[%s] %s %dB\n%s\n%s\n" % (
                            time.strftime("%m-%d %H:%M:%S"), key,
                            len(plain), plain.decode("utf-8", "replace"),
                            "-" * 60))
            # 回归活动 PV 跳过（2026-11-13 实机 crashlog 309-313 行）：
            # 客户端收到 getReturnInfo 的 200 后**无条件**调用
            # PlayerReturnPVCtrl.StartPlayPV()（0x22959c0），后者又无条件加载
            # DaBao/AVGLanguage/Credits/PlayerReturn.prefab（0x2295d44）。
            # 该热更包的 shader blob 只有 Vulkan 变体，GLES 设备在
            # AssetBundle.LoadAsset 报 "Desired shader compiler platform 5 is
            # not available in shader blob" 并冻住加载画面。
            # 2026-11-13 第 3 轮实机：回 503 会触发客户端 5 次重试并弹
            # 「连接超时」（关闭按钮无响应）。改为 200 + JSON null，让
            # tBaseRequest<T>::SuccessJsonHandler 在 json==null 时跳过
            # successCallBack（即 RequestGetPVInfoHandle/StartPlayPV），
            # 同时不触发网络重试。形态可用 GF_RETURNBACK_PV_MODE 切换。
            skip_pv = (key == "Returnback/getReturnInfo"
                       and handlers.returnback_pv_skip())
            if skip_pv:
                mode = handlers.returnback_pv_skip_mode()
                if mode == "empty":
                    logline("   -> 200 gw %s [skip-pv] mode=empty" % key)
                    return self._send(200, "", "text/plain")
                resp = {"null": None, "array": [], "object": {}}.get(mode, None)
                logline("   -> 200 gw %s [skip-pv] mode=%s" % (key, mode))
            else:
                resp = handlers.dispatch(key, uid, req_obj)
                if key == "Gun/combineGun" and isinstance(resp, dict) and "_combine_error" in resp:
                    reason = resp["_combine_error"]
                    message = {"no-core":"替代核心不足", "full":"人形已满编", "level":"人形等级不足",
                               "missing-cost":"扩编消耗配置缺失", "materials":"扩编材料已变化"}.get(reason, "扩编失败，请重新选择人形")
                    return self._send(200, "error:1|" + message + "\n", "text/plain")
                # 506 CheckWWWError：202 提示并释放队列。拒单必须跳过成就、ACK 和成功回调。
                if isinstance(resp, dict):
                    if "__raw_text__" in resp and str(resp["__raw_text__"]).startswith("error:"):
                        raw_out = str(resp["__raw_text__"])
                        logline("   -> 200 gw %s [raw] resp=%r" % (key, raw_out))
                        return self._send(200, raw_out, "text/plain")
                    message = None
                    if key in ("Gun/eatGun", "Gun/setWishGun", "Gun/wishGunDevelop"):
                        reason = resp.get("_feed_error" if key == "Gun/eatGun" else "_wish_error")
                        if reason:
                            message = {
                                "invalid-capsule": "增幅胶囊数量无效。", "no-item9": "增幅胶囊不足。",
                                "no-gun": "请重新选择强化人形。", "no-food": "请选择有效的强化素材。",
                                "invalid-growth": "无法计算强化上限。",
                                "limit": "该目标已获得，请重新选择定向目标。", "capacity": "人形仓库空间不足。",
                                "busy": "制造栏位已占用。", "funds": "制造资源或契约不足。",
                                "event or selection": "请重新选择有效的定向目标。",
                            }.get(reason, "无法制造，请检查活动与栏位。")
                            logline("%s rejected: %s" % (key, reason))
                    elif key in ("Dorm/giftToGun", "Dorm/giftToSangvis") and resp.get("status") == 0:
                        # 506 成功回调不查 status，直接扣本地礼物。
                        message = "赠送失败，请检查目标的好感、经验上限和礼物数量。"
                    elif key == "Dorm/gasha_draw" and resp.get("num") == 0:
                        message = "采购币不足或采购池已变化，请确认后再试。"
                    elif key == "Dorm/gasha_exchange" and not (resp.get("dorm_with_user_id") or resp.get("exchange_skin")):
                        message = "兑换券不足、装扮已拥有或奖品已变化。"
                    elif key in ("Mall/quickBuyResource", "Gun/developMultiGun"):
                        field = "_quick_buy_error" if key == "Mall/quickBuyResource" else "_multi_develop_error"
                        if field in resp:
                            reason = resp[field]
                            message = {
                                "invalid-gems": "分配的钻石数量无效。", "no-gems": "钻石不足。",
                                "invalid-costs": "制造资源参数无效。", "slot-range": "制造栏位不足。",
                                "no-resource": "制造资源不足。", "no-contract": "人形制造契约不足。",
                                "no-quick-contract": "快速制造契约不足。", "pool": "人形制造失败，请稍后重试。",
                            }.get(reason, "操作失败，请稍后重试。")
                    if message:
                        return self._send(200, "error:202|" + message, "text/plain")
                # 统一成就后置：必须在成功 handler 已落 L1 后、响应返回客户端前。
                # 事件增量只由 achievement_system.after_request 的明确路由表决定，
                # 业务 handler 零散改动不会漏掉 home/任务等下一次快照同步。
                if resp is not None:
                    try:
                        import achievement_system as _ach
                        _ach.after_request(key, uid, req_obj, resp)
                    except Exception:
                        logline("!! achievement after_request failed %s\n%s"
                                % (key, traceback.format_exc()[-900:]))
            if isinstance(resp, dict) and "__raw_text__" in resp:
                raw_out = str(resp["__raw_text__"])
                logline("   -> 200 gw %s [raw] req=%r resp=%r"
                        % (key, plain[:160].decode("utf-8", "replace"), raw_out))
                return self._send(200, raw_out, "text/plain")
            unhandled = resp is None and not skip_pv
            if unhandled:
                # 诊断用：未注册端点把自身名字回给客户端，弹窗/日志即可定位。
                resp = {"gfserver_unhandled": key}
            payload = json.dumps(resp, ensure_ascii=False)
            if key in PLAIN_ACK_ROUTES:
                # 明文 ack 端点：响应载荷**不 gzip 且不带 '#' 前缀**。
                # 客户端这些端点的 SuccessHandleData 用 AC.AuthCode::Decode
                # （不剥 '#'、不解压）校验「解密结果 == "[]"」
                # （ConnectionController::CheckONE 反汇编 2026-10-05）；
                # 带 '#' 或 gzip 都会解出非 "[]" → 「程序运行错误！请重新登录！」。
                body_out = gfcrypto.encode_bytes(payload, sign)
            else:
                body_out = "#" + gfcrypto.encode_json_text(payload, sign)
            logline("   -> 200 gw %s [%s] req=%r resp=%dB"
                    % (key, "未注册兜底" if unhandled else "handler",
                       plain[:160].decode("utf-8", "replace"), len(body_out)))
            if key.startswith("Gun/") or key.startswith("Fairy/"):
                # 编成类端点的响应原文落盘（CheckONE 校验「解密结果=="[]"」的
                # 逐字节比对用；body 含 '#' 前缀，正是客户端 WWW.text 收到的）。
                with _log_lock:
                    with open(os.path.join(LOG_DIR, "mission_bodies.log"),
                              "a", encoding="utf-8") as f:
                        f.write("[resp %s] %s\n%s\n%s\n" % (
                            time.strftime("%m-%d %H:%M:%S"), key, body_out,
                            "-" * 60))
            if key.startswith("Mission/") and '"win_type_ids"' in payload:
                # 验收取证（第 65 轮）：此前 mission_bodies.log 只落 Gun/Fairy
                # 响应，验收员无法从该文件复核判胜/判负的顶层 win_type_ids
                # （实测 grep 'resp=' / 'win_type_ids' 均为 0，只能回退到
                # stdout）。这里补落「载荷里真的带判胜字段」的 Mission/* 响应
                # 原文（明文 payload，便于 grep）；普通 startTurn/endTurn/
                # teamMove 响应不满足条件，日志体积可控。
                with _log_lock:
                    with open(os.path.join(LOG_DIR, "mission_bodies.log"),
                              "a", encoding="utf-8") as f:
                        f.write("[resp %s] %s\n%s\n%s\n" % (
                            time.strftime("%m-%d %H:%M:%S"), key, payload,
                            "-" * 60))
            return self._send(200, body_out)
        if (form.get("a") or [""])[0] in ("bannerAndSpot", "banner", "spot"):
            # 首页「小电视」横幅 + 据点图位（transit 域，明文表单）。数据在
            # content/banner.json（按 mtime 热加载，改完不用重启）：
            #   {"banner": [EventBannerInfo...], "spot": [...]}
            # 客户端按 EventBannerInfo 解析 banner 行（键名反汇编自
            # EventBannerInfo..ctor）：id/pic/type/order/delay/start_time/
            # end_time/extra/iftimelimit；pic 会拼成 "activity/<pic>" 从 CDN
            # 取图（HomeEventBarItemController::Init 里的 'activity/' 字面量）。
            # 缺文件或解析失败 = 回空 banner/spot（客户端显示空面板）。
            # Err_No 必须是 **100**（int）：反汇编 WaitForBannerAndAnounceEvent
            # 状态机（0x38006c0 起）只认 err_no==0x64 才继续解析 banner/spot，
            # 回 0 会整段跳过 → 「当前不存在生效中的小电视」。
            payload = {"Err_No": 100, "Err_Msg": "", "banner": [], "spot": []}
            try:
                with open(os.path.join(CONTENT_DIR, "banner.json"),
                          encoding="utf-8") as f:
                    extra = json.load(f)
                if isinstance(extra, dict):
                    payload.update(extra)
            except (OSError, ValueError):
                pass
            # 动态联动：把当前「采购设置」选中的自选主题官方横幅置顶到轮播首位（去重）
            try:
                import procurement_themes as _pt
                sel = _pt.selected(os.path.join(BASE, "data", "outfit_rate.json"))
                tid = sel[0] if sel else 0
                if tid:
                    pic = _pt.banner(tid)
                    if pic and os.path.isfile(os.path.join(CDN_DIR, pic)):
                        cur = list(payload.get("banner") or [])
                        cur = [b for b in cur if isinstance(b, dict) and b.get("pic") != pic]
                        cur.insert(0, {
                            "id": 9100 + int(tid),
                            "pic": pic,
                            "type": 2,
                            "order": 0,
                            "delay": 5,
                            "start_time": 1700000000,
                            "end_time": 2000000000,
                            "extra": "",
                            "iftimelimit": False,
                        })
                        for idx_b, b in enumerate(cur):
                            b["order"] = idx_b
                        payload["banner"] = cur
            except Exception as _e:
                logline("   banner theme hook err: %s" % _e)
            logline("   -> 200 %s (banner=%d spot=%d)"
                    % ((form.get("a") or [""])[0],
                       len(payload.get("banner") or []),
                       len(payload.get("spot") or [])))
            return self._send(200, json.dumps(payload, ensure_ascii=False))
        if (form.get("a") or [""])[0] == "heartBeatPacket":
            # 登录后的心跳（transit 域，c=user&a=heartBeatPacket&zone_id&user_id&update_time）
            logline("   -> 200 heartBeatPacket user_id=%s"
                    % (form.get("user_id") or [""])[0])
            return self._send(200, json.dumps({"Err_No": "0", "Err_Msg": ""}))
        if (qs.get("c") or form.get("c") or [""])[0] == "micasdk":
            # SDK 支付商品列表（打开商城时拉取，GET 走 query）。响应内容放
            # content/player/products.json（热加载），格式见 handlers.pay_products。
            if (qs.get("a") or form.get("a") or [""])[0] == "getProducts":
                body_out = json.dumps(handlers.pay_products(), ensure_ascii=False)
                logline("   -> 200 micasdk getProducts (%dB)" % len(body_out))
                return self._send(200, body_out)
            logline("   -> 200 micasdk %s (empty)"
                    % ((qs.get("a") or form.get("a") or [""])[0]))
            return self._send(200, json.dumps({"Err_No": "0", "Err_Msg": ""}))
        logline("   -> 501 gw act=%r (未实现) form_keys=%s"
                % (act, sorted(form.keys())))
        self._send(200, "error:1|gfserver: 该接口未实现(%s)\n" % act, "text/plain")


class GfServer(ThreadingHTTPServer):
    daemon_threads = True
    # 默认 backlog 只有 5。客户端热更时 DownLoadThread 会同时开 20+ 条连接，
    # 超出部分的 SYN 直接被 RST，.NET 侧报 ConnectFailure (Connection refused)，
    # 表现为「检测到有资源需要更新」却永远下不下来。设备上 ss -lnt 实测 Send-Q=5。
    request_queue_size = 128
    # 平台差异：
    # - Windows 的 SO_REUSEADDR 允许第二个进程绑定已被占用的端口，两个 gfserver
    #   会同时监听 80/443、各写各的 l1.json。关掉复用，让重复启动在 bind 阶段失败。
    # - Linux/Android 的 SO_REUSEADDR 语义不同，只允许复用处于 TIME_WAIT 的端口，
    #   不会让两个活着的进程共享同一端口。上一实例关闭后端口会卡在 TIME_WAIT
    #   约 60 秒，若这里关掉复用，新实例 bind 直接失败（Android 上表现为
    #   PyException: SystemExit: 2），所以非 Windows 必须打开。
    allow_reuse_address = os.name != "nt"
    # SO_REUSEPORT 两边都必须关：它才真会让两个进程同时监听同一端口。
    allow_reuse_port = False

    def get_request(self):
        try:
            return self.socket.accept()
        except OSError as e:
            logline("!! accept aborted: %r" % (e,))
            raise

    def handle_error(self, request, client_address):
        logline("!! server-side error %s\n%s" % (client_address, traceback.format_exc()))


def make_tls_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.set_servername_callback(_sni_log)
    crt = os.environ.get("GF_CERT") or os.path.join(CERT_DIR, "server.crt")
    key = os.environ.get("GF_KEY") or os.path.join(CERT_DIR, "server.key")
    if not (os.path.isfile(crt) and os.path.isfile(key)):
        print("缺少证书：\n  crt=%s\n  key=%s\n"
              "可用 GF_CERT / GF_KEY（或 GF_CERT_DIR）指定其他路径。"
              % (crt, key), file=sys.stderr, flush=True)
        sys.exit(1)
    ctx.load_cert_chain(crt, key)
    return ctx


def _sni_log(sslsoc, sni, ctx):
    logline("   [tls hello sni=%r]" % sni)


# 端口绑定的重试策略。Android 上前一个实例刚退出时，8080/8443 可能还在
# TIME_WAIT（或刚被系统回收），bind 会短暂失败；原来一次失败就 sys.exit(2)，
# 用户看到的就是 Chaquopy 抛的 "SystemExit: 2"。最多试 3 次、每次间隔 2 秒，
# 仍失败才按原样报错退出。
BIND_ATTEMPTS = 3
BIND_RETRY_DELAY = 2.0


def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    refresh_cdn_index()
    load_content_keys()
    load_dedup_alias()
    # 两个端口都绑成功后才起服务线程：https 失败时先把已建好的 httpd 关掉
    # 再重试，这样每轮重试不会多留一个已 bind 的监听 socket。
    httpd = httpsd = None
    bind_err = (PORT_HTTP, "未执行绑定")
    for attempt in range(1, BIND_ATTEMPTS + 1):
        bind_err = None
        try:
            httpd = GfServer((BIND_HOST, PORT_HTTP), Handler)
        except OSError as e:
            bind_err = (PORT_HTTP, e)
        else:
            try:
                httpsd = GfServer((BIND_HOST, PORT_HTTPS), Handler)
            except OSError as e:
                httpd.server_close()
                httpd = None
                bind_err = (PORT_HTTPS, e)
        if bind_err is None:
            break
        if attempt < BIND_ATTEMPTS:
            print("端口 %d 绑定失败（第 %d/%d 次）：%s，%.0f 秒后重试"
                  % (bind_err[0], attempt, BIND_ATTEMPTS, bind_err[1],
                     BIND_RETRY_DELAY), file=sys.stderr, flush=True)
            time.sleep(BIND_RETRY_DELAY)
    if httpd is None or httpsd is None:
        port, e = bind_err
        print("端口 %d 绑定失败：%s" % (port, e), file=sys.stderr, flush=True)
        print("已有 gfserver 在运行？先执行 stop_server.bat 再启动。",
              file=sys.stderr, flush=True)
        sys.exit(2)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    print("gfserver http  %s (bind %s:%d)" % (PUBLIC_BASE, BIND_HOST, PORT_HTTP), flush=True)

    httpsd.daemon_threads = True
    httpsd.socket = make_tls_context().wrap_socket(httpsd.socket, server_side=True)
    t2 = threading.Thread(target=httpsd.serve_forever, daemon=True)
    t2.start()
    print("gfserver https https://%s:%d (self-signed, bind %s:%d)"
          % (PUBLIC_HOST, PORT_HTTPS, BIND_HOST, PORT_HTTPS), flush=True)
    print("logs ->", LOG_DIR, flush=True)
    if sys.platform.startswith("linux") or hasattr(sys, "getandroidapilevel"):
        try:
            import local_ui
            local_ui.install()
        except Exception:
            logline("native settings unavailable " + traceback.format_exc()[-600:])

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("bye", flush=True)


if __name__ == "__main__":
    main()
