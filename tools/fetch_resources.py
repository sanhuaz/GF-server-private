#!/usr/bin/env python3
"""从 GitHub Releases 下载资源分卷，校验后流式解压到 android3060/。

为什么要它：仓库里 11GB 的资源不可能塞进 app 本体，所以打进 GitHub Releases
分卷，由服务端按需拉下来落地。这是宿主侧的同名脚本；正本（设备内运行的那份）
在 android-server/app/src/main/python/fetch_resources.py，两边的核心函数
（validate_url / open_url / stream_to / download_part / extract_into / run 等）
逐行一致，CLI 只多一层 argparse。

分卷约定（与 dist/ 目录一致）：
    res-android3060-part-aa .. -af    基础卷，每卷 < 1.9GB（GitHub 单文件上限 2GB）
    res-android3060-extra-*           190307 增量覆盖包（同一个 Release 目录）
    SHA256SUMS.txt                    每卷一行，格式 "<sha256> *<文件名>"

190307 增量包（EXTRA_PREFIX）：443 张图片、4 份目录 JSON、15 个 canonical AB
与 190307 清单，归档成员以 data/ 开头，解压到服务端根目录
（dest = <root>/data/cdn/android3060）。基础卷与增量包在同一次 run() 里逐卷
下载校验后分别流式解压，最后统一清理分卷。

已装过基础资源的设备自动跳过基础卷，只补增量包。判定见 base_installed()：基础卷
全部下载并流式解压成功后在 <root>/data/cdn/android3060.base-ok 写「本次基础卷集」
的完成标记（卷名 + sha256），标记一致才算已装；缓存里还残留基础分卷或 .part、
或标记与源上卷集不一致都不算已装，接着完成/重拉，避免把解压到一半的设备误判
成已装而永久缺文件。v0.2.0 及更早（无标记）按 android3060 第一层 *.ab 数量判定。
force_base 强制重新下载基础卷。
增量包本身若已就位（EXTRA_PACKS 的 need 判据全部满足），也不重复下载，
直接返回「基础资源与增量资源包均已就位，无需下载」。

增量包是外置下载内容（新增资源包一律不进服务端 APK），解压到服务端根目录时
必须走 extra_member_allowed() 白名单：只允许 data/cdn/、data/theme_icons/ 与
4 份只读目录 JSON，并拒绝脚本/可执行后缀，避免远端归档覆盖代码或玩家数据。

所有失败都会经 explain_fetch_error() 翻成可操作的中文（TLS 中断提示填代理/
换源），原始原因保留在尾部。

解压是流式的：把分卷按序拼成一个只读流交给 tarfile，不落地中间 tar，
省掉一份 11GB 的临时文件。归档成员逐个校验后手写落地，不使用
tarfile.extract（该接口在旧版本有路径穿越问题）。

安全约束（硬性）：
  * 只允许 http / https；
  * 发请求前解析 host，任一地址落在环回/私有/链路本地/保留/组播段就拒绝；
  * 每一跳重定向都重新校验，防止被 302 到内网；
  * SHA256SUMS.txt 来自远端、属于不可信输入，其中的文件名只允许纯文件名；
    归档成员同样只允许落在目标目录内部。

两条例外，都不削弱防 SSRF 的意图：
  * host 直接写 IP 字面量时照原规则判定 —— 手写内网地址没有借口；
  * host 是域名、解析结果落在**代理 fake-ip 池**时放行。那是代理软件 TUN 模式
    接管 DNS 的标记（真连接由 VPN 层按 SNI 还原），本地根本看不到真实地址；
    死守本地解析只会在开着代理的用户身上误杀（`github.com -> 198.18.3.226`）。
    该段没有任何真实主机，未装代理时不可路由，不构成 SSRF 通路。

用法：
    python -I tools/fetch_resources.py \\
        --base-url https://github.com/<owner>/<repo>/releases/download/res-v1 \\
        --dest server/data/cdn/android3060 \\
        --proxy http://127.0.0.1:端口   （端口是电脑上代理软件的 HTTP 端口）

    --allow-local                    放行 127.0.0.1（仅本机自测）
    --keep-parts                     解压后保留分卷
    --prefix                         基础卷前缀（默认 res-android3060-part-）
    --proxy                          HTTP 代理；国内直连 GitHub TLS 会被阻断
    --force-base                     强制重新下载基础卷（忽略完成标记）
"""

import argparse
import hashlib
import io
import ipaddress
import json
import os
import socket
import ssl
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CHUNK = 1 << 20
SUMS_NAME = "SHA256SUMS.txt"
DEFAULT_PREFIX = "res-android3060-part-"
# 190307 增量覆盖包（443 张图片、4 份目录 JSON、15 个 AB、190307 清单）：
# 归档成员以 data/ 开头，解压到服务端根目录（dest = <root>/data/cdn/android3060）。
EXTRA_PREFIX = "res-android3060-extra-"
PROGRESS_NAME = "progress.json"

# 增量包「已装」判据（与 android 版 fetch_resources EXTRA_PACKS 一致）。
# need 每一项是 ("目录", 扩展名, 最少个数) 或 ("目录", 文件名前缀, 扩展名, 最少个数)，
# 指该目录**第一层**普通文件的计数（os.scandir，目录不存在按 0）。
EXTRA_PACKS = (
    {"prefix": EXTRA_PREFIX + "190307",
     "label": "190307 增量资源包",
     "need": (("data/theme_icons", ".png", 291),
              ("data/cdn", "loginbg_", ".jpg", 28),
              ("data/cdn", "banner_", ".jpg", 84))},
)

_EXTRA_JSON_ALLOW = frozenset((
    "data/events_catalog.json",
    "data/login_backgrounds.json",
    "data/procurement_banners.json",
    "data/procurement_themes.json",
))
_EXTRA_DENY_SUFFIX = (".py", ".pyc", ".pyo", ".so", ".dex", ".jar", ".apk",
                      ".sh", ".php", ".jsp")

# 代理软件 TUN 模式下的 fake-ip 池：域名被回一个假地址，真实连接由 VPN 层
# 按 TLS SNI 还原。Clash / mihomo 默认 198.18.0.1/16 + fdfe:dcba:9876::/126，
# Surge 用 198.18.0.0/15，这里取并集。这段地址在本机没有真实主机
# （没装代理时直接不可路由），所以放行它不构成 SSRF 通路。
FAKE_IP_NETS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fdfe:dcba:9876::/48"),
)

# 显式列出不该访问的网段。不用 ip.is_private / is_loopback 那一组属性：
# 它们的语义随 Python 版本漂移（3.11 把 100.64.0.0/10 算 private，3.13 起
# 改成 False），而手机里嵌的是 3.11、宿主是 3.14 —— 同一份安全判定不能
# 在两端给出不同答案。表按 IANA special-purpose registry 列。
BLOCKED_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)


def is_public(ip):
    """能不能当公网目标。fake-ip 不在此列（调用方先一步特判放行）。"""
    return not any(ip in net for net in BLOCKED_NETS)

# 网络被掐断时 SSL read 不一定报错（表现为永久阻塞），所以每卷都带断点续传，
# 单卷最多重试 RETRIES 轮；READ_TIMEOUT 是单次 socket 读的静默上限。
RETRIES = 6
READ_TIMEOUT = 45
socket.setdefaulttimeout(READ_TIMEOUT)

# 进度文件：Java 侧每秒读一次画进度条。写 .tmp 再 rename，避免读到半截 JSON。
# 命令行版本不设路径，report_progress 静默空转。
_PROGRESS_PATH = [None]


def report_progress(phase, label="", done=0, total=0, extra=None):
    """把当前阶段写进 progress.json（失败静默，进度不影响主流程）。"""
    path = _PROGRESS_PATH[0]
    if path is None:
        return
    payload = {"phase": phase, "label": label,
               "done": int(done), "total": int(total),
               "ts": int(time.time())}
    if extra:
        payload.update(extra)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


# ---------------------------------------------------------------- 用户可读错误

class FetchError(RuntimeError):
    """已经翻译成用户能看懂的中文的拉取失败（保留原始原因便于排查）。"""


def _unwrap_reason(exc):
    reason = getattr(exc, "reason", None)
    return reason if reason is not None else exc


def _has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def explain_fetch_error(exc, what="拉取资源", log=None):
    """把底层网络/校验异常翻成用户能看懂的中文提示。

    用户侧只看到纯中文的原因与可操作建议（国内直连 GitHub 的 TLS 被阻断 →
    填代理/换源）；底层原始异常串只通过 log 写日志，不拼进返回值。
    """
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return ("%s失败：服务器返回 HTTP 404（源地址或文件名不对）。"
                    "请长按「从 GitHub 拉资源」检查源地址。" % what)
        if exc.code in (403, 429):
            return ("%s失败：GitHub 返回 HTTP %d（可能触发限流）。"
                    "请稍后重试，或在长按菜单更换源地址/代理。" % (what, exc.code))
        return "%s失败：服务器返回 HTTP %d。" % (what, exc.code)
    if isinstance(exc, ValueError):
        text = str(exc)
        if _has_cjk(text):
            # 我们自己的校验/校验失败等中文说明通常已经写得清楚
            return "%s失败：%s" % (what, text)
        # 未预期的英文 ValueError（如 urllib 的 Invalid IPv6 URL）：原串只写日志
        if log is not None:
            try:
                log("  原始错误：%s" % text)
            except Exception:  # noqa: BLE001 - 日志失败不影响主流程
                pass
        return "%s失败：源地址或参数格式不合法，请检查后重试。" % what
    root = _unwrap_reason(exc)
    detail = str(root)
    low = detail.lower()
    if log is not None:
        try:
            log("  原始错误：%s" % detail)
        except Exception:  # noqa: BLE001 - 日志失败不影响主流程
            pass
    if isinstance(root, ssl.SSLCertVerificationError) or "certificate" in low:
        return ("%s失败：HTTPS 证书校验不通过。"
                "请检查网络环境，或换一个源地址。" % what)
    if ("unexpected_eof" in low or "eof occurred" in low
            or "connection reset" in low or "aborted" in low
            or "broken pipe" in low
            or ("ssl" in low and "handshake" in low)):
        return ("%s失败：与服务器的 TLS 连接被中断。\n"
                "常见原因：国内网络直连 GitHub 被阻断。\n"
                "请在管理台长按「从 GitHub 拉资源」填写 HTTP 代理"
                "（MuMu 填 http://10.0.2.2:端口（端口是电脑上代理软件的 HTTP 端口）；"
                "真机填 http://电脑局域网IP:端口，"
                "并让代理软件允许局域网连接），或把源地址换成镜像/局域网源。"
                % what)
    if isinstance(root, (socket.timeout, TimeoutError)) or "timed out" in low:
        return ("%s失败：连接超时。可能是网络不通或被墙，"
                "请检查网络或填写代理后重试。" % what)
    if ("name or service not known" in low or "getaddrinfo" in low
            or "nodename nor servname" in low
            or "temporary failure in name resolution" in low):
        return ("%s失败：域名解析失败。请检查网络/DNS，"
                "或把源地址换成镜像/局域网源。" % what)
    if isinstance(root, ConnectionRefusedError) or "refused" in low:
        return ("%s失败：连接被拒绝。如果是代理，请确认代理已开启、"
                "端口正确（仅支持 http:// 代理）并允许局域网连接。" % what)
    # 兜底（2026-12-20 复核）：其它 SSL/网络错误也不能把原始英文串直接丢给用户。
    # 典型：WRONG_VERSION_NUMBER（代理端口填成 HTTPS/SOCKS 端口）、
    # TLSV1_ALERT_PROTOCOL_VERSION（中间设备掐 TLS）、Remote end closed
    # connection without response（对端直接断连）。原始串只进日志。
    if isinstance(root, (ssl.SSLError, ssl.CertificateError)):
        return ("%s失败：与服务器的安全连接（TLS）握手失败。"
                "常见原因：国内网络直连 GitHub 被阻断，或代理端口不是 HTTP 代理端口。\n"
                "请长按「从 GitHub 拉资源」检查 HTTP 代理"
                "（MuMu 填 http://10.0.2.2:端口，真机填 http://电脑局域网IP:端口，"
                "端口是电脑上代理软件的 HTTP 代理端口），或更换源地址。" % what)
    if "remote end closed" in low or "without response" in low:
        return ("%s失败：服务器在响应前就断开了连接。"
                "常见原因：网络/代理不稳定，或目标地址不是有效的下载目录。"
                "请检查网络或代理后重试。" % what)
    if isinstance(root, (OSError, socket.error)):
        return ("%s失败：与服务器的连接被中断。请检查网络与 WiFi，"
                "或长按「从 GitHub 拉资源」填写 HTTP 代理后重试，"
                "也可以更换源地址。" % what)
    return "%s失败：网络或校验异常，请检查网络/代理或更换源地址后重试" % what


def fetch_text_retry(url, allow_local, proxy=None, log=print,
                     label=SUMS_NAME, attempts=4):
    """取小文本文件（SHA256SUMS.txt）带短重试，避免 GitHub 抖动直接整次失败。"""
    last = None
    for i in range(1, attempts + 1):
        try:
            return fetch_text(url, allow_local, proxy)
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (400, 401, 403, 404, 410):
                raise
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - 网络异常重试
            last = exc
        if i < attempts:
            log("  拉取 %s 失败（第 %d/%d 次）：%s；稍后重试"
                % (label, i, attempts,
                   explain_fetch_error(last, "拉取 " + label, log=log)))
            time.sleep(min(5, 1.5 * i))
    raise last


# ---------------------------------------------------------------- URL 安全校验

def validate_url(url, allow_local=False, via_proxy=False):
    """只放行公网 http(s)。不合规抛 ValueError。

    via_proxy 为真表示这次请求走显式 HTTP 代理，目标域名由代理端解析，
    本地 DNS 结果说明不了任何事，所以跳过本地判定（写死的 IP 字面量照旧拦）。
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError as exc:
        raise ValueError("源地址格式不合法，请检查 URL 是否有多余括号或空格") from exc
    if parsed.scheme not in ("http", "https"):
        raise ValueError("只允许 http/https，收到：%s" % url)
    host = parsed.hostname
    if not host:
        raise ValueError("URL 没有主机名：%s" % url)
    if allow_local and host in ("127.0.0.1", "localhost", "::1"):
        return url

    literal = _as_ip(host)
    if literal is not None:
        _reject_private(literal, host, text=host, literal=True)
        return url
    if via_proxy:
        return url

    infos = socket.getaddrinfo(host, None)
    parsed_addrs = []
    for info in infos:
        addr = info[4][0]
        ip = _as_ip(addr)
        if ip is None:
            continue
        if is_fake_ip(ip):
            # 出现 fake-ip 就说明本地 DNS 被代理接管了，同一次解析的其余
            # 结果同样不可信；真假交给代理端判断。
            return url
        parsed_addrs.append((ip, addr))
    for ip, addr in parsed_addrs:
        _reject_private(ip, host, text="%s -> %s" % (host, addr))
    return url


def _as_ip(text):
    try:
        return ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return None


def _reject_private(ip, host, text=None, literal=False):
    if is_public(ip):
        return
    detail = text or "%s -> %s" % (host, ip)
    if literal and is_fake_ip(ip):
        raise ValueError(
            "拒绝环回/私有/保留地址：%s\n"
            "  这是代理软件（Clash / Surge / 加速器）的 fake-ip 段，"
            "不能直接当服务器地址用。\n"
            "  请把源地址写成域名（如 https://github.com/...），"
            "让代理自己还原真实地址。" % detail)
    raise ValueError(
        "拒绝环回/私有/保留地址：%s\n"
        "  如果你开着代理 / 加速器，是它的 fake-ip 把域名指到了假地址。\n"
        "  两个办法：把代理地址填进长按菜单的「代理」一项；"
        "或者在代理里把 %s 设为真实解析（fake-ip-filter）。" % (detail, host))


def is_fake_ip(ip):
    """是不是代理软件 TUN 模式的 fake-ip 应答地址。"""
    return any(ip in net for net in FAKE_IP_NETS)


def normalize_proxy(proxy):
    """把 "host:port" / "http://host:port" 归一成 http://host:port；空返回 None。

    代理是通道不是被抓取的目标，所以这里不套用 validate_url 的内网拦截：
    MuMu 走 http://10.0.2.2:端口，真机走 http://192.168.x.x:端口 都是正常用法。
    """
    if proxy is None:
        return None
    text = str(proxy).strip()
    if not text:
        return None
    try:
        parsed = urllib.parse.urlparse(
            text if "://" in text else "http://" + text)
    except ValueError as exc:
        raise ValueError("代理地址格式不合法，请检查（如 http://电脑局域网IP:端口）") from exc
    if parsed.scheme != "http":
        raise ValueError("代理只支持 http://，收到：%s" % proxy)
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        # parsed.port 对非数字/越界端口抛英文 ValueError（Port could not be cast...）
        raise ValueError("代理端口需为 1-65535 的整数，请检查代理地址") from exc
    if not host or not port:
        raise ValueError("代理需要 host:port，收到：%s" % proxy)
    return "http://%s:%d" % (host, port)


def safe_name(name):
    """校验纯文件名（SHA256SUMS 里的一行）。"""
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError("非法文件名：%r" % name)
    return name


def safe_under(root, rel):
    """把归档内相对路径解析成绝对路径，并确保没有跑出 root。"""
    rel = rel.replace("\\", "/")
    if rel.startswith("/"):
        raise ValueError("归档里有绝对路径：%s" % rel)
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts:
        raise ValueError("归档里有空成员名")
    if any(p == ".." for p in parts):
        raise ValueError("归档里有上跳路径：%s" % rel)
    root_abs = Path(root).resolve()
    target = root_abs.joinpath(*parts).resolve()
    if not target.is_relative_to(root_abs):
        raise ValueError("归档成员逃出目标目录：%s" % rel)
    return target


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub Releases 会 302 到 objects.githubusercontent.com，每一跳都要复验。"""

    def __init__(self, allow_local, via_proxy=False):
        self.allow_local = allow_local
        self.via_proxy = via_proxy

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl, self.allow_local, self.via_proxy)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url, allow_local=False, proxy=None, headers=None):
    via_proxy = bool(proxy)
    validate_url(url, allow_local, via_proxy)
    handlers = [SafeRedirect(allow_local, via_proxy)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    hdrs = {"User-Agent": "gfserver-fetch/1"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    return opener.open(req, timeout=READ_TIMEOUT)


def fetch_text(url, allow_local, proxy=None):
    with open_url(url, allow_local, proxy) as resp:
        return resp.read().decode("utf-8", "replace")


def probe_size(url, allow_local, proxy):
    """用 Range: bytes=0-0 探分卷总长（GitHub 支持 206）。拿不到返回 0。"""
    try:
        with open_url(url, allow_local, proxy, {"Range": "bytes=0-0"}) as resp:
            content_range = resp.headers.get("Content-Range") or ""
            if "/" in content_range:
                tail = content_range.rsplit("/", 1)[1].strip()
                if tail.isdigit():
                    return int(tail)
            return int(resp.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001 - 探测失败不影响主流程
        return 0


def stream_to(url, fh, allow_local, label, log, proxy=None,
              start=0, expect_total=0):
    """把 url 的内容写进已打开的文件句柄。本函数不接触任何路径。

    start > 0 时发 Range 请求续传；服务端若不认 Range（回 200 而不是 206），
    就把文件截断重新写。返回写入完成后的总字节数。
    """
    headers = {}
    if start > 0:
        headers["Range"] = "bytes=%d-" % start
    with open_url(url, allow_local, proxy, headers) as resp:
        if start > 0 and resp.getcode() != 206:
            log("  %s 服务端不支持 Range（HTTP %s），从头重下"
                % (label, resp.getcode()))
            fh.seek(0)
            fh.truncate()
            start = 0
        length = int(resp.headers.get("Content-Length") or 0)
        total = expect_total or (length + start)
        done = start
        last_pct = -1
        last_report = 0.0
        while True:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if total:
                # 进度文件按“每秒一次”刷新，Java 侧才能算出瞬时速度；
                # 日志仍按 5% 打，避免刷屏。
                now = time.time()
                if now - last_report >= 1.0:
                    last_report = now
                    report_progress("download", label, done, total)
                pct = int(done * 100.0 / total)
                if pct != last_pct and pct % 5 == 0:
                    last_pct = pct
                    log("%s %d%%  %.0f/%.0f MB" % (label, pct,
                                                   done / 1048576.0,
                                                   total / 1048576.0))
            elif done % (64 * CHUNK) == 0:
                log("%s %.0f MB" % (label, done / 1048576.0))
    return done


def download_part(url, part_path, tmp_path, expect_size, expect_sha,
                  allow_local, proxy, log, label):
    """下载一卷并校验。断点续传，单卷最多 RETRIES 轮，成功后改名为正式文件。

    校验失败的分卷直接删掉重下（半截文件无法判断坏在哪个字节）。
    """
    for attempt in range(1, RETRIES + 1):
        have = tmp_path.stat().st_size if tmp_path.is_file() else 0
        if expect_size and have > expect_size:
            tmp_path.unlink()
            have = 0
        if expect_size and have == expect_size:
            if sha256_file(tmp_path) == expect_sha:
                tmp_path.replace(part_path)
                return True
            log("  %s 已有分卷校验不符，重下" % label)
            tmp_path.unlink()
            have = 0
        if have:
            log("  %s 续传，从 %.0f MB 起（第 %d/%d 轮）"
                % (label, have / 1048576.0, attempt, RETRIES))
        try:
            with tmp_path.open("r+b" if have else "wb") as fh:
                fh.seek(have)
                stream_to(url, fh, allow_local, label, log, proxy,
                          start=have, expect_total=expect_size)
        except Exception as exc:  # noqa: BLE001 - 网络异常一律重试
            log("  %s 第 %d/%d 轮中断：%s" % (label, attempt, RETRIES, exc))
            if attempt == RETRIES:
                raise
            time.sleep(min(20, 3 * attempt))
            continue

        size = tmp_path.stat().st_size
        if expect_size and size != expect_size:
            log("  %s 只到 %d / %d 字节，下一轮续传" % (label, size, expect_size))
            if attempt == RETRIES:
                raise ValueError("下载不完整：%s（%d/%d）"
                                 % (label, size, expect_size))
            continue

        report_progress("verify", label, size, size)
        got = sha256_file(tmp_path)
        if got != expect_sha:
            log("  %s sha256 不符，删掉重下\n    期望 %s\n    实际 %s"
                % (label, expect_sha, got))
            tmp_path.unlink()
            if attempt == RETRIES:
                raise ValueError("校验失败：%s" % label)
            continue

        tmp_path.replace(part_path)
        return True
    return False


def sha256_file(path):
    d = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            d.update(chunk)
    return d.hexdigest()


def parse_sums(text):
    """解析 "sha256 *name" / "sha256  name" 两种写法。"""
    sums = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        digest = parts[0].lower()
        name = parts[-1]
        if name.startswith("*"):
            name = name[1:]
        sums[name] = digest
    return sums


class ConcatReader(io.RawIOBase):
    """把多个分卷按顺序暴露成一个只读流，供 tarfile 流式读取。"""

    def __init__(self, paths):
        self._paths = list(paths)
        self._idx = 0
        self._fp = None

    def readable(self):
        return True

    def _open_next(self):
        if self._idx >= len(self._paths):
            return False
        self._fp = Path(self._paths[self._idx]).open("rb")
        return True

    def readinto(self, buf):
        while True:
            if self._fp is None and not self._open_next():
                return 0
            n = self._fp.readinto(buf)
            if n:
                return n
            self._fp.close()
            self._fp = None
            self._idx += 1

    def close(self):
        if self._fp is not None:
            self._fp.close()
            self._fp = None
        super().close()


def extra_member_allowed(name):
    """增量包成员白名单（增量包解到服务端根目录，不能覆盖代码/玩家数据）。

    按 safe_under 同一口径归一化：拒绝绝对路径、空路径以及任何 "." / ".."
    段（防止 "data/cdn/evil.py/." 之类经 safe_under 过滤后变成 .py 落地）。
    归一化后允许：
      * data/cdn/ 或 data/theme_icons/ 之下（含 "data"、"data/cdn" 这类目录成员）；
      * 4 份只读目录 JSON。
    任何以脚本/可执行后缀结尾的成员一律拒绝（大小写不敏感）。
    """
    rel = str(name).replace("\\", "/")
    if rel.startswith("/"):
        return False
    rel = rel.rstrip("/")
    if not rel:
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    rel = "/".join(parts)
    low = rel.lower()
    if low.endswith(_EXTRA_DENY_SUFFIX):
        return False
    if rel in _EXTRA_JSON_ALLOW:
        return True
    if rel == "data":
        return True
    for prefix in ("data/cdn", "data/theme_icons"):
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    return False


def extract_into(tar, dest_root, log, allow=None):
    """逐个成员校验后手写落地；跳过链接与设备节点。

    allow 为 None 时保持原有行为（基础卷）；传入谓词时逐个成员先过白名单，
    不允许的成员直接抛 FetchError 停止解压（不静默跳过远端归档里的可疑条目）。
    路径穿越/非法成员名同样抛 FetchError（不让原始 ValueError 漏给用户）。
    """
    dest_abs = Path(dest_root).resolve()
    # 基础卷从 android3060 起写，增量包从服务端根写。与 Payload 的两项精确白名单一致。
    root = server_root_of(dest_abs) if dest_abs.name == "android3060" else dest_abs
    protected = set()
    if (root / ".keep-local-resources").is_file():
        protected = {
            root / "data/cdn/ResConfigLocal",
            root / "data/cdn/android3060/b8cda06cd1530368cc826d447442e1f7cd67f4f6asset_textlpatch.ab",
        }
    count = 0
    total = 0
    for member in tar:
        if allow is not None and not allow(member.name):
            label = getattr(tar, "name", "") or ""
            head = ("增量包 %s 含不允许的文件" % label) if label else "增量包含不允许的文件"
            raise FetchError(
                "%s：%s，已停止解压"
                "（只允许 data/cdn/、data/theme_icons/ 与只读目录 JSON）"
                % (head, member.name))
        try:
            target = safe_under(dest_abs, member.name)
        except ValueError as exc:
            raise FetchError("归档成员路径非法：%s（%s）"
                             % (member.name, exc)) from exc
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if not member.isfile():
            continue
        if target in protected and target.is_file() and target.stat().st_size > 0:
            log("保留本地热补丁：" + target.name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        src = tar.extractfile(member)
        if src is None:
            continue
        with src, target.open("wb") as out:
            while True:
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
        count += 1
        total += member.size
        if count % 200 == 0:
            report_progress("extract", "", total, 0, {"files": count})
        if count % 500 == 0:
            log("  解压 %d 个文件 / %.2f GB" % (count, total / 1073741824.0))
    return count, total


# 已装过基础资源的判定阈值：基础卷解压后 android3060 里有上万个 .ab，
# 5000 是安全下限（远大于增量包概不会带来的数量）。
INSTALLED_AB_MIN = 5000


def count_ab_files(path):
    """统计目录第一层里 *.ab 的个数（只数普通文件，失败返回 0）。"""
    n = 0
    try:
        with os.scandir(path) as it:
            for entry in it:
                if entry.name.endswith(".ab") and entry.is_file():
                    n += 1
    except OSError:
        return 0
    return n


# ------------------------------------------------------- 基础卷「已装」判定（v0.2.1）
#
# 只看 dest 里 *.ab 数量会把「解压到一半被中断」的设备误判成已装：基础卷 11GB
# 全部下载完才开始流式解压，进程在中途被杀时目录里可能已有几千个 .ab，再点
# 拉取就会跳过基础卷，剩下的文件永远缺失。因此成功解压后写一份完成标记，
# 标记与源上的基础卷集（卷名 + sha256）一致才算已装。

BASE_OK_SUFFIX = ".base-ok"


def base_ok_mark(dest_path):
    """完成标记路径：<服务端根>/data/cdn/android3060.base-ok（与资源目录同级）。"""
    dest_path = Path(dest_path)
    return dest_path.parent / (dest_path.name + BASE_OK_SUFFIX)


def base_volume_id(base_names, sums):
    """基础卷集的指纹文本（每行 "<sha256>  <卷名>"，行尾带换行）。"""
    lines = []
    for name in sorted(base_names):
        lines.append("%s  %s" % (sums.get(name, ""), name))
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def pending_base_parts(work):
    """缓存目录里还没处理完的**基础**分卷（名字以基础卷前缀开头）。

    分卷只在全部解压成功之后才会在 [4/4] 被删除，所以这里非空就说明上一次
    基础卷没走完，目标目录可能是半截，必须继续（已校验通过的分卷会被复用）。
    增量包的残留（res-android3060-extra-*.tar / .part）不算：增量是按包逐个
    解压的，其残留不会让基础资源变成半截，不能因此把 11GB 基础卷重下重解。
    """
    found = []
    try:
        with os.scandir(work) as it:
            for entry in it:
                if not entry.name.startswith(DEFAULT_PREFIX):
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                found.append(entry.name)
    except OSError:
        return []
    return sorted(found)


def base_installed(dest_path, work, base_names, sums, force_base=False, log=print):
    """基础卷是否已装。返回 (installed, reason)。

    reason 取值（run() 用来写中文日志）：
      force    用户勾了强制重下；
      absent   没有基础卷 / 没有完成标记且 .ab 不够；
      pending  缓存里还有上次没处理完的基础分卷，必须继续；
      mark     完成标记存在且与源上的卷集一致；
      stale    完成标记存在但卷集变了（源上基础卷更新），要重拉；
      count    老设备（v0.2.0 及更早，无标记）按 .ab 数量判定已装。
    读标记/扫目录遇到 OSError 一律按「不存在」处理，不抛异常。
    """
    if force_base:
        return False, "force"
    if not base_names:
        return False, "absent"
    if pending_base_parts(work):
        return False, "pending"
    mark = base_ok_mark(dest_path)
    try:
        text = mark.read_text(encoding="utf-8")
    except OSError:
        text = None
    if text is not None:
        if text == base_volume_id(base_names, sums):
            return True, "mark"
        return False, "stale"
    if count_ab_files(dest_path) >= INSTALLED_AB_MIN:
        return True, "count"
    return False, "absent"


def _log_base_state(reason, dest_path):
    """把 base_installed 的判据来源写成人话（run() 用）。"""
    if reason == "force":
        return "按用户要求强制重新下载基础卷"
    if reason == "mark":
        return "基础资源已安装（完成标记一致）"
    if reason == "count":
        return ("基础资源已安装（按资源包数量 %d 个判定，无完成标记）"
                % count_ab_files(dest_path))
    if reason == "pending":
        return "检测到上次拉取未完成（缓存里还有基础分卷），继续完成基础卷"
    if reason == "stale":
        return "基础资源卷已更新，需要重新拉取基础卷"
    return "基础资源未安装"


def write_base_ok(dest_path, base_names, sums, log=None):
    """基础卷全部解压成功后写完成标记（先写 .tmp 再 os.replace，原子生效）。

    写入失败抛 FetchError：宁可让本次 run 失败，也不能让用户以为完成了却没留
    标记（下次会被当成半截设备重拉 11GB）。原始 OSError 只写日志，用户只见中文。
    """
    mark = base_ok_mark(dest_path)
    tmp = mark.with_name(mark.name + ".tmp")
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(base_volume_id(base_names, sums), encoding="utf-8")
        os.replace(str(tmp), str(mark))
    except OSError as exc:
        if log is not None:
            try:
                log("  写完成标记失败（%s）：%s" % (mark, exc))
            except Exception:  # noqa: BLE001 - 日志失败不影响抛错
                pass
        raise FetchError(
            "基础资源已解压，但写完成标记失败。"
            "请检查磁盘空间/权限后重试。") from exc


def _download_volumes(names, sums, base, work, allow_local, proxy_url, log, tag=""):
    """逐卷下载并校验，返回本地分卷路径列表。

    单卷失败统一翻成 FetchError：ValueError 是我们的中文字样校验错误，其余
    走 explain_fetch_error（TLS 中断/超时/拒绝/404 等给可操作的建议）。
    """
    local_parts = []
    for i, name in enumerate(names, 1):
        label = "%s[%d/%d] %s" % (tag, i, len(names), name)
        try:
            safe_name(name)
            expect = sums[name]
            part_path = safe_under(work, name)
            tmp_path = safe_under(work, name + ".part")

            if part_path.is_file() and sha256_file(part_path) == expect:
                log("  %s 已存在且校验通过，跳过" % label)
                local_parts.append(part_path)
                continue

            url = "%s/%s" % (base, urllib.parse.quote(name))
            size = probe_size(url, allow_local, proxy_url)
            if size:
                log("  %s 共 %.0f MB" % (label, size / 1048576.0))
            download_part(url, part_path, tmp_path, size, expect,
                          allow_local, proxy_url, log, label)
        except ValueError as exc:
            msg = str(exc)
            if _has_cjk(msg):
                # safe_name/safe_under/download_part 抛出的都是我们写好的中文校验错误
                raise FetchError("下载 %s 失败：%s" % (name, msg)) from exc
            # 标准库/第三方英文 ValueError（如 Content-Length 非数字）：原串只写日志
            try:
                log("  原始错误：%s" % msg)
            except Exception:  # noqa: BLE001 - 日志失败不影响抛错
                pass
            raise FetchError(
                "下载 %s 失败：下载数据格式异常，请重试或更换源地址。" % name) from exc
        except FetchError:
            raise
        except Exception as exc:  # noqa: BLE001 - 网络异常统一翻成中文
            raise FetchError(explain_fetch_error(exc, "下载 %s" % name,
                                                 log=log)) from exc
        log("  %s sha256 OK" % label)
        local_parts.append(part_path)
    return local_parts


def _extract_volumes(parts, dest_root, log, allow=None):
    """把分卷按序拼成只读流，流式解压到 dest_root。返回 (文件数, 字节数)。"""
    report_progress("extract", "解压中", 0, 0)
    reader = ConcatReader(str(p) for p in parts)
    with tarfile.open(fileobj=io.BufferedReader(reader), mode="r|") as tf:
        return extract_into(tf, dest_root, log, allow=allow)


def server_root_of(dest_path):
    """把 dest（<root>/data/cdn/android3060）折算成服务端根目录；否则取父目录。"""
    dest_path = Path(dest_path)
    if (dest_path.name == "android3060" and dest_path.parent.name == "cdn"
            and dest_path.parent.parent.name == "data"):
        return dest_path.parents[2]
    return dest_path.parent


def _count_layer(directory, prefix, suffix):
    """统计目录第一层普通文件里「文件名以 prefix 开头且以 suffix 结尾」的个数。"""
    n = 0
    try:
        with os.scandir(directory) as it:
            for entry in it:
                name = entry.name
                if not name.endswith(suffix):
                    continue
                if prefix and not name.startswith(prefix):
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                n += 1
    except OSError:
        return 0
    return n


# EXTRA_PACKS.need 规则 -> 缺项中文名（extra_pack_missing 的描述用）。
_NEED_LABELS = {
    ("data/theme_icons", "", ".png"): "采购主题图标",
    ("data/cdn", "loginbg_", ".jpg"): "登录背景",
    ("data/cdn", "banner_", ".jpg"): "采购横幅",
}


def extra_pack_missing(server_root):
    """返回还没就位的增量包中文描述列表；全部就位返回 []。

    判据与 EXTRA_PACKS 一致（管理台 AdminActivity.extraPackHint 同步）。
    目录不存在按 0 计，不抛异常。
    """
    root = Path(server_root)
    missing = []
    for pack in EXTRA_PACKS:
        labels = []
        for rule in pack["need"]:
            if len(rule) == 3:
                directory, suffix, minimum = rule
                prefix = ""
            else:
                directory, prefix, suffix, minimum = rule
            if _count_layer(root / directory, prefix, suffix) < minimum:
                labels.append(_NEED_LABELS.get((directory, prefix, suffix),
                                               prefix or directory))
        if labels:
            missing.append("%s（缺 %s）" % (pack["label"], "/".join(labels)))
    return missing


def _cleanup_work(work):
    """删除进度文件（progress.json / .tmp）后再删空的 .dl 缓存目录。

    以前只删分卷再 work.rmdir()，progress.json 还在导致 rmdir 静默失败，
    成功后 .dl 目录仍残留。进度文件清理失败也不影响主流程。
    """
    work = Path(work)
    for name in (PROGRESS_NAME, "progress.tmp"):
        try:
            (work / name).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        work.rmdir()
    except OSError:
        pass


def _purge_cached_volumes(work):
    """删掉缓存目录里所有资源分卷与半截分卷（基础卷/增量包，含 .part）。

    早退分支（资源已就位、源上没有增量行）也必须清掉上次中断留下的分卷，
    否则 .dl 里会永久残留约 0.4GB 的增量包或基础分卷。
    """
    work = Path(work)
    try:
        entries = list(os.scandir(work))
    except OSError:
        return
    for entry in entries:
        name = entry.name
        if not (name.startswith(DEFAULT_PREFIX) or name.startswith(EXTRA_PREFIX)
                or name.endswith(".part")):
            continue
        try:
            if entry.is_file():
                (work / name).unlink(missing_ok=True)
        except OSError:
            pass


def run(base_url, dest, allow_local=False, keep_parts=False,
        prefix=DEFAULT_PREFIX, proxy="", force_base=False, log=print):
    """给 Java / 命令行共用的入口。返回一句话结果；失败抛 FetchError。"""
    base = str(base_url).rstrip("/")
    try:
        proxy_url = normalize_proxy(proxy)
    except ValueError as exc:
        # CLI/Java 都只认 FetchError；中文自写消息透传，英文异常走 explain_fetch_error
        if _has_cjk(str(exc)):
            raise FetchError("拉取失败：%s" % exc) from exc
        raise FetchError(explain_fetch_error(exc, "拉取资源", log=log)) from exc
    dest_path = Path(str(dest)).resolve()
    dest_path.mkdir(parents=True, exist_ok=True)
    work = (dest_path.parent / (dest_path.name + ".dl")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    _PROGRESS_PATH[0] = work / PROGRESS_NAME
    report_progress("sums", "取 SHA256SUMS.txt")

    log("源   %s" % base)
    log("目标 %s" % dest_path)
    log("缓存 %s" % work)
    log("代理 %s" % (proxy_url or "（直连）"))

    log("[1/4] 取 SHA256SUMS.txt")
    try:
        sums = parse_sums(fetch_text_retry("%s/%s" % (base, SUMS_NAME),
                                           allow_local, proxy_url,
                                           log=log, label=SUMS_NAME))
    except Exception as exc:  # noqa: BLE001 - 统一翻成用户能看懂的中文
        raise FetchError(explain_fetch_error(exc, "拉取 SHA256SUMS.txt",
                                             log=log)) from exc
    if not sums:
        raise FetchError("SHA256SUMS.txt 是空的，请检查源地址是否正确")

    # 增量包前缀可能与自定义 prefix 重叠（--prefix res-android3060-），基础卷
    # 必须显式排除 EXTRA_PREFIX，否则增量 tar 会被当基础卷解到 dest 且绕过白名单。
    base_names = sorted(n for n in sums
                        if n.startswith(prefix) and not n.startswith(EXTRA_PREFIX))
    extra_names = sorted(n for n in sums if n.startswith(EXTRA_PREFIX))
    # 本次的基础卷集（是否跳过都要先留一份：写完成标记时 base_names 可能已被清空）
    base_set = list(base_names)

    server_root = server_root_of(dest_path)

    # 老设备已装基础资源：0.4GB 增量不值得再下 11GB 基础卷。判定见 base_installed
    # （完成标记 / 缓存残留 / .ab 数量），不能只看数量——解压到一半的设备必须继续。
    skipped_base = False
    if base_names and prefix == DEFAULT_PREFIX:
        installed, reason = base_installed(dest_path, work, base_names, sums,
                                           force_base, log)
        log("      %s" % _log_base_state(reason, dest_path))
        if installed:
            log("      已跳过基础卷，只补增量包（省下约 11 GB 下载）")
            base_names = []
            skipped_base = True

    # 已装基础资源且增量包已经就位：重复下载 0.4GB 没有意义，直接返回。
    if skipped_base and extra_names and not extra_pack_missing(server_root):
        log("      增量包已在设备上，无需重复下载")
        report_progress("done", "完成", 0, 0, {"files": 0})
        # 早退分支也要清掉上次中断残留的分卷/.part，再删进度文件与空目录
        _purge_cached_volumes(work)
        _cleanup_work(work)
        return "完成：基础资源与增量资源包均已就位，无需下载"

    # 源上没有增量行（例如旧的 SHA256SUMS 只有 6 个基础卷）而基础资源已装：
    # 资源其实齐全，不能报「没有可下载的分卷」。
    if skipped_base and not extra_names:
        log("      基础资源已跳过，源上也没有增量资源包，无需下载")
        report_progress("done", "完成", 0, 0, {"files": 0})
        _purge_cached_volumes(work)
        _cleanup_work(work)
        return "完成：基础资源已就位，源上没有增量资源包"

    if not base_names and not extra_names:
        raise FetchError("没有可下载的分卷（前缀 %s / %s）" % (prefix, EXTRA_PREFIX))
    log("      基础卷 %d 个，增量包 %d 个" % (len(base_names), len(extra_names)))

    log("[2/4] 逐卷下载并校验")
    base_parts = _download_volumes(base_names, sums, base, work,
                                   allow_local, proxy_url, log)
    extra_parts = _download_volumes(extra_names, sums, base, work,
                                    allow_local, proxy_url, log)

    count = 0
    total = 0

    log("[3/4] 流式解压")
    if base_parts:
        log("      基础卷 -> %s" % dest_path)
        base_count, base_total = _extract_volumes(base_parts, dest_path, log)
        log("      基础卷落地 %d 个文件，%.3f GB"
            % (base_count, base_total / 1073741824.0))
        # 基础卷全部解压成功之后才写完成标记（失败/中断不留标记，下次继续）。
        write_base_ok(dest_path, base_set, sums, log=log)
        log("      完成标记写入 %s" % base_ok_mark(dest_path))
        if not keep_parts:
            # 基础卷已完整落地并写好完成标记：立刻删掉基础分卷。否则后续增量包
            # 解压失败时残留的基础分卷会让下次判定成 pending，把 11GB 重解一遍。
            for p in base_parts:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            base_parts = []
        count += base_count
        total += base_total
    else:
        log("      基础卷已跳过（目标目录已有资源）")

    if extra_parts:
        # 增量包成员以 data/ 开头，要解到服务端根目录：dest = <root>/data/cdn/android3060。
        if server_root == dest_path.parent:
            log("      目标不是 <root>/data/cdn/android3060，增量包按同级目录解到 %s"
                % server_root)
        log("      增量包 -> %s" % server_root)
        # 增量包必须**逐个**解压：tarfile 的 r| 流读到第一个归档的
        # end-of-archive 双零块就停，拼流只会解出第一个包、其余静默丢弃。
        # 按文件名升序依次解压，后解的自然覆盖先解的（新的覆盖旧的）。
        extra_count = 0
        extra_total = 0
        for one in extra_parts:
            c, b = _extract_volumes([one], server_root, log,
                                    allow=extra_member_allowed)
            log("      %s 落地 %d 个文件，%.3f GB"
                % (Path(one).name, c, b / 1073741824.0))
            extra_count += c
            extra_total += b
        log("      增量包合计落地 %d 个文件，%.3f GB"
            % (extra_count, extra_total / 1073741824.0))
        count += extra_count
        total += extra_total

    report_progress("done", "完成", count, total, {"files": count})

    all_parts = base_parts + extra_parts
    if not keep_parts:
        log("[4/4] 清理分卷")
        for p in all_parts:
            p.unlink(missing_ok=True)
        _purge_cached_volumes(work)
        _cleanup_work(work)
    else:
        log("[4/4] 保留分卷在 %s" % work)

    note = "（已跳过基础卷，只补增量包）" if skipped_base else ""
    return "完成%s：%d 个文件，%.2f GB" % (note, count, total / 1073741824.0)


def main(argv=None):
    ap = argparse.ArgumentParser(description="下载并解压 GitHub Releases 资源分卷")
    ap.add_argument("--base-url", required=True,
                    help="放分卷的目录 URL，末尾不加斜杠")
    ap.add_argument("--dest", required=True, help="解压目标目录（android3060）")
    ap.add_argument("--allow-local", action="store_true",
                    help="放行 127.0.0.1 / localhost / ::1（仅本机自测）")
    ap.add_argument("--keep-parts", action="store_true", help="解压后保留分卷")
    ap.add_argument("--prefix", default=DEFAULT_PREFIX)
    ap.add_argument("--proxy", default="",
                    help="HTTP 代理，如 http://127.0.0.1:端口"
                         "（端口是电脑上代理软件的 HTTP 端口）")
    ap.add_argument("--force-base", action="store_true",
                    help="强制重新下载基础卷（不跳过已装的基础资源）")
    args = ap.parse_args(argv)
    try:
        print(run(args.base_url, args.dest, args.allow_local,
                  args.keep_parts, args.prefix, args.proxy, args.force_base))
    except FetchError as exc:
        sys.stderr.write("%s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
