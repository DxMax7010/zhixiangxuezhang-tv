#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
聚合上游视频源 -> 实测存活 -> 生成订阅文件

用法:
    python scripts/sync.py              # 抓取 + 测活 + 生成
    python scripts/sync.py --no-probe   # 只抓取不测活（离线调试）
    python scripts/sync.py --max 30     # 限制发布条目数

输出:
    config.json           LibreTV-SourceList v2 订阅文件（手机/电视填这个链接）
    vod.txt               纯接口清单，一行一个
    dist/status.json      每个源的实测明细
    dist/config-full.json 全量清单（含未通过测活的，作备用）
"""

import argparse
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT, "sources")
DIST_DIR = os.path.join(ROOT, "dist")

CST = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = 8
WORKERS = 16
MAX_VOD = 40
MAX_LIVE = 12
DEFAULT_PROXY = "https://gh-proxy.com/"

VOD_OK_MARKERS = ('"list"', '"code":1', '"code": 1', "<list", "vod_id", "<video>")
PROXY_PREFIXES = ("https://gh-proxy.com/", "https://ghproxy.net/",
                  "https://ghfast.top/", "https://mirror.ghproxy.com/")

RAW_RE = re.compile(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$")


# ---------------------------------------------------------------- 基础工具

def now_cst():
    return datetime.now(CST)


def log(msg):
    print(msg, flush=True)


def http_get(url, timeout=TIMEOUT, limit=200 * 1024):
    """返回 (status_code, text, elapsed_ms, error)"""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(limit)
            code = resp.getcode()
        elapsed = int((time.time() - started) * 1000)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", errors="replace")
        return code, text, elapsed, None
    except urllib.error.HTTPError as e:
        return e.code, "", int((time.time() - started) * 1000), "HTTP %s" % e.code
    except (socket.timeout, TimeoutError):
        return 0, "", int((time.time() - started) * 1000), "超时"
    except urllib.error.URLError as e:
        return 0, "", int((time.time() - started) * 1000), str(e.reason)[:80]
    except Exception as e:  # noqa: BLE001
        return 0, "", int((time.time() - started) * 1000), str(e)[:80]


def normalize_api(url):
    if not url:
        return ""
    url = str(url).strip().strip('"').strip("'")
    if not url.startswith(("http://", "https://")):
        return ""
    while url.endswith("/"):
        url = url[:-1]
    return url


def origin_of(url):
    m = re.match(r"(https?://[^/]+)", url)
    return m.group(1) if m else ""


def canonical(url):
    """把镜像/加速地址还原成原始地址，用于去重"""
    u = url.strip()
    for p in PROXY_PREFIXES:
        if u.startswith(p):
            u = u[len(p):]
            break
    m = re.match(r"^https?://cdn\.jsdelivr\.net/gh/([^/@]+)/([^@/]+)@([^/]+)/(.+)$", u)
    if m:
        u = "https://raw.githubusercontent.com/%s/%s/%s/%s" % m.groups()
    u = re.sub(r"^https?://", "", u.lower()).split("?")[0]
    return u.rstrip("/")


def dedupe_key(url):
    """按 主机 + 路径 去重，忽略协议与查询串"""
    return canonical(url)


def clean_name(name, fallback=""):
    name = (name or "").strip()
    name = re.sub(r"\[\s*\d+\s*ms\s*\]", "", name)
    name = re.sub(r"[🚀⚡🔥💎✨🌟⭐📡🎬🎞️]", "", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name or fallback


def proxy_for(url, prefix):
    """GitHub 原始地址套加速前缀，其余原样返回"""
    if prefix and url.startswith("https://raw.githubusercontent.com/"):
        return prefix + url
    return url


def mirror_candidates(url, prefixes):
    """
    为 GitHub 原始地址生成镜像候选链（按国内可访问性排序）：
    jsDelivr -> 各级加速前缀 -> 原始地址
    非 GitHub 地址直接返回自身。
    """
    m = RAW_RE.match(url)
    if not m:
        return [url]
    user, repo, branch, path = m.groups()
    out = ["https://cdn.jsdelivr.net/gh/%s/%s@%s/%s" % (user, repo, branch, path)]
    for p in prefixes:
        out.append(p + url)
    out.append(url)
    return out


# ---------------------------------------------------------------- 上游解析

def load_json_lenient(text):
    """TVBox 配置常见 BOM 头、// 行注释、尾逗号，直接 json.loads 会失败"""
    t = text.lstrip("\ufeff").strip()
    try:
        return json.loads(t)
    except Exception:  # noqa: BLE001
        pass
    t = "\n".join(ln for ln in t.splitlines() if not ln.strip().startswith("//"))
    t = re.sub(r"/\*.*?\*/", "", t, flags=re.S)
    i, j = t.find("{"), t.rfind("}")
    if i > 0 and j > i:
        t = t[i:j + 1]
    t = re.sub(r",\s*([}\]])", r"\1", t)
    return json.loads(t)


def parse_tvbox(text):
    data = load_json_lenient(text)
    vod = []
    for site in data.get("sites") or []:
        if site.get("type") == 1:
            api = normalize_api(site.get("api", ""))
            if api:
                vod.append({"name": clean_name(site.get("name")), "url": api})
    return vod


def parse_libretv(text):
    data = json.loads(text)
    if isinstance(data, list):
        data = {"sources": data}
    vod, live = [], []
    for item in data.get("sources") or []:
        api = normalize_api(item.get("url") or item.get("baseUrl") or "")
        if api:
            vod.append({"name": clean_name(item.get("name")), "url": api})
    for item in data.get("liveSources") or []:
        u = normalize_api(item.get("url", ""))
        if u:
            live.append({"name": clean_name(item.get("name")), "url": u,
                         "epg": item.get("epg", "")})
    return vod, live


def parse_plain(text):
    vod = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        api = normalize_api(line.split()[0])
        if api:
            vod.append({"name": "", "url": api})
    return vod


def parse_live_text(text, name="", epg=""):
    """把一份 m3u / txt 直播文本解析成直播源列表（单条地址也支持）"""
    live = []
    stripped = text.strip()
    if stripped.startswith(("http://", "https://")) and "\n" not in stripped:
        live.append({"name": clean_name(name) or origin_of(stripped),
                     "url": stripped, "epg": epg})
        return live
    cur_name = ""
    for line in stripped.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            cur_name = line.split(",", 1)[-1].strip()
        elif line and not line.startswith("#"):
            url = line.split()[0]
            if normalize_api(url):
                live.append({"name": clean_name(cur_name) or clean_name(name) or origin_of(url),
                             "url": url, "epg": epg})
                cur_name = ""
    return live


def auto_parse_subscription(text, url, name=""):
    """自动识别订阅内容格式：LibreTV-SourceList / TVBox 配置 / 纯文本 / m3u。
    返回 (vod_list, live_list, fmt_desc)。对应客户端『粘贴地址即订阅』的体验。"""
    t = text.lstrip("\ufeff").strip()
    # 1) JSON 类优先：TVBox(sites/lives) 或 LibreTV(sources/liveSources)
    #    注意：TVBox 配置的 rules 正则里常含 #EXTINF 字样，不能用「全文含 #EXTINF」判 m3u
    if t.startswith(("{", "[")):
        try:
            data = load_json_lenient(t)
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict):
            if "sources" in data or "liveSources" in data:
                v, l = parse_libretv(t)
                return v, l, "libretv"
            if "sites" in data or "lives" in data:
                return parse_tvbox(t), [], "tvbox"
        elif isinstance(data, list):
            # 裸数组视为点播源
            v, l = parse_libretv(t)
            return v, l, "libretv"
    # 2) 直播列表：m3u / txt —— 只看开头几行，避免 JSON 正文里的 #EXTINF 误命中
    head = "\n".join(t.splitlines()[:5])
    if head.startswith("#EXTM3U") or "#EXTINF:" in head:
        return [], parse_live_text(t, name), "m3u"
    # 3) 兜底：一行一个接口的纯文本
    return parse_plain(t), [], "plain"


def collect_subscriptions(subs_conf, prefixes):
    """拉取『订阅清单』里的每条地址，自动识别格式并聚合。
    与 collect(采集上游) 并列，最终一起进入去重/测活池。"""
    vod_pool, live_pool, errors = [], [], []
    entries = [e for e in (subs_conf.get("subscriptions") or [])
               if e.get("enabled", True) and e.get("url")]
    for e in entries:
        name, url = clean_name(e.get("name")), normalize_api(e.get("url", ""))
        epg = e.get("epg", "")
        if not url:
            continue
        used, text, ms, err = fetch_upstream(url, prefixes)
        if err or not text.strip():
            errors.append("订阅[%s]拉取失败: %s" % (name or url[:40], err or "空内容"))
            log("  ! 订阅不可用: %s (%s)" % (name or url[:40], err))
            continue
        try:
            v, l, fmt = auto_parse_subscription(text, url, name)
        except Exception as ex:  # noqa: BLE001
            errors.append("订阅[%s]解析失败: %s" % (name or url[:40], ex))
            log("  ! 订阅解析失败: %s (%s)" % (name or url[:40], ex))
            continue
        for item in v:
            item["origin"] = name or "订阅"
        for item in l:
            item["origin"] = name or "订阅"
            if not item.get("epg") and epg:
                item["epg"] = epg
        vod_pool.extend(v)
        live_pool.extend(l)
        log("  + 订阅[%s] %s: 点播 %d / 直播 %d" % (name or url[:40], fmt, len(v), len(l)))
    return vod_pool, live_pool, errors


# ---------------------------------------------------------------- 测活

def probe_search(url, keyword="庆余年"):
    """用真实关键词搜一次，判断能否搜出带播放地址的条目。
    注意：部分站点有 Cloudflare 人机校验，脚本侧会被拦，浏览器可过，
    因此结果只作参考，不用于剔除主列表。"""
    probe = url + ("&" if "?" in url else "?") + "ac=videolist&wd=" + urllib.parse.quote(keyword)
    code, text, ms, err = http_get(probe, limit=64 * 1024)
    if err or code != 200:
        return False, 0
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return False, 0
    items = data.get("list") or []
    return bool(items), len(items)


def probe_vod(url, attempt=2):
    probe = url + ("&ac=list" if "?" in url else "?ac=list")
    last = None
    for i in range(attempt):
        code, text, ms, err = http_get(probe, limit=64 * 1024)
        if err:
            last = {"ok": False, "ms": ms, "http": code, "reason": err}
        elif code != 200:
            last = {"ok": False, "ms": ms, "http": code, "reason": "HTTP %s" % code}
        else:
            head = text[:4000]
            if any(m in head for m in VOD_OK_MARKERS):
                ok, cnt = probe_search(url)
                return {"ok": True, "ms": ms, "http": code, "reason": "",
                        "search_ok": ok, "search_count": cnt}
            if head.lstrip().startswith(("{", "<")):
                ok, cnt = probe_search(url)
                return {"ok": True, "ms": ms, "http": code, "reason": "格式存疑但可访问",
                        "search_ok": ok, "search_count": cnt}
            last = {"ok": False, "ms": ms, "http": code, "reason": "返回内容异常",
                    "search_ok": False, "search_count": 0}
        if i + 1 < attempt:
            time.sleep(0.6)
    return last


def resolve_live(url, prefixes):
    """逐个镜像尝试，返回 (最终发布地址, 探测结果)"""
    last = {"ok": False, "ms": 0, "http": 0, "reason": "无可用地址"}
    for cand in mirror_candidates(url, prefixes):
        res = probe_live(cand, attempt=1)
        if res["ok"]:
            return cand, res
        last = res
        time.sleep(0.3)
    return url, last


def probe_live(url, attempt=2):
    last = None
    for i in range(attempt):
        code, text, ms, err = http_get(url, limit=8 * 1024)
        if err:
            last = {"ok": False, "ms": ms, "http": code, "reason": err}
        elif "#EXTM3U" in text or "#EXTINF" in text:
            return {"ok": True, "ms": ms, "http": code, "reason": "m3u"}
        elif ",#genre#" in text or re.search(r"^[^\n]+,[^\n]*http", text):
            return {"ok": True, "ms": ms, "http": code, "reason": "txt"}
        else:
            last = {"ok": False, "ms": ms, "http": code, "reason": "不是有效直播列表"}
        if i + 1 < attempt:
            time.sleep(0.6)
    return last


# ---------------------------------------------------------------- 主流程

def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def tvbox_key(url, used):
    """TVBox 要求 key 唯一且尽量是纯字母数字，用主机名派生"""
    host = origin_of(url).split("://")[-1]
    base = re.sub(r"[^a-z0-9]", "", host.lower())[:16] or "site"
    key, n = base, 2
    while key in used:
        key = "%s%d" % (base, n)
        n += 1
    used.add(key)
    return key


def build_tvbox(sources, lives, updated_at):
    """生成 TVBox / 影视仓可用的单仓配置（sites 为 CMS 接口，lives 为 m3u）"""
    used, sites = set(), []
    for s in sources:
        sites.append({
            "key": tvbox_key(s["url"], used),
            "name": s["name"],
            "type": 1,              # 1 = 苹果CMS 采集接口
            "api": s["url"],
            "searchable": 1,
            "quickSearch": 1,
            "filterable": 0,        # 多数采集站不支持分类筛选，关掉更稳
        })
    live_items = []
    for l in lives:
        item = {"name": l["name"], "type": 0, "url": l["url"], "playerType": 1}
        if l.get("epg"):
            item["epg"] = l["epg"]
        live_items.append(item)
    return {
        "name": "我的影视源 · TVBox",
        "version": 1,
        "updated_at": updated_at,
        "spider": "",               # 无爬虫，全部走 CMS 直连
        "wallpaper": "",
        "logo": "",
        "sites": sites,
        "lives": live_items,
        "parses": [],
        "flags": [],
        # 老版 TVBox(如 takagen99/Box v1.0.0-alpha)的 parseJson 会无条件遍历
        # ads / ijk，字段缺失会空指针报"解析配置失败"。补空数组兼容老版客户端；
        # 新版 App 会忽略这两个字段，无副作用。
        "ads": [],
        "ijk": [],
    }


def merge_dedupe(pool, seen):
    out = []
    for item in pool:
        key = dedupe_key(item["url"])
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def fetch_upstream(url, prefixes):
    """抓取上游文件：原始地址优先，失败则依次降级到 jsDelivr / 加速前缀"""
    cands = [url] + [c for c in mirror_candidates(url, prefixes) if c != url]
    last = (0, "", 0, "无可用地址")
    for cand in cands:
        code, text, ms, err = http_get(cand, timeout=15)
        if not err and code == 200 and text.strip():
            return cand, text, ms, None
        last = (code, text, ms, err)
        time.sleep(0.8)
    return url, last[1], last[2], last[3]


def collect(conf, prefixes):
    vod_pool, live_pool, errors = [], [], []
    entries = [e for e in (conf.get("vod") or []) if e.get("enabled", True)]
    entries += [e for e in (conf.get("live") or []) if e.get("enabled", True)]

    for entry in entries:
        name, kind, url = entry.get("name", ""), entry.get("type", ""), entry.get("url", "")
        if not url:
            continue
        if kind == "m3u":
            live_pool.append({"name": name or origin_of(url), "url": url,
                              "epg": entry.get("epg", ""), "origin": name})
            continue

        used, text, ms, err = fetch_upstream(url, prefixes)
        if err or not text.strip():
            errors.append("%s 拉取失败: %s" % (name, err or "空内容"))
            log("  ! 上游不可用: %s (%s)" % (name, err))
            continue
        if used != url:
            log("  ~ %s 改走镜像: %s" % (name, used[:48]))
        try:
            if kind == "tvbox":
                v, l = parse_tvbox(text), []
            elif kind == "libretv":
                v, l = parse_libretv(text)
            elif kind == "plain":
                v, l = parse_plain(text), []
            else:
                errors.append("%s 未知类型 %s" % (name, kind))
                continue
        except Exception as e:  # noqa: BLE001
            errors.append("%s 解析失败: %s" % (name, e))
            log("  ! 上游解析失败: %s (%s)" % (name, e))
            continue

        for item in v:
            item["origin"] = name
        for item in l:
            item["origin"] = name
        vod_pool.extend(v)
        live_pool.extend(l)
        log("  + %s: 点播 %d / 直播 %d" % (name, len(v), len(l)))

    return vod_pool, live_pool, errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-probe", action="store_true")
    parser.add_argument("--max", type=int, default=MAX_VOD)
    args = parser.parse_args()

    started = now_cst()
    log("== 同步开始 %s" % started.strftime("%Y-%m-%d %H:%M:%S %z"))

    conf = load_json(os.path.join(SRC_DIR, "upstreams.json"), {})
    custom = load_json(os.path.join(SRC_DIR, "custom.json"), {})
    subs = load_json(os.path.join(SRC_DIR, "subscriptions.json"), {})
    prefixes = conf.get("live_mirrors") or ["https://gh-proxy.com/"]

    log("[1/4] 拉取上游")
    vod_pool, live_pool, errors = collect(conf, prefixes)

    # 订阅清单：与采集上游并列拉取，自动识别格式后并入同一去重/测活池
    if subs.get("subscriptions"):
        log("[1/4] 拉取订阅清单（%d 条）" % len(subs["subscriptions"]))
        sv, sl, se = collect_subscriptions(subs, prefixes)
        vod_pool += sv
        live_pool += sl
        errors += se

    custom_vod = [{"name": clean_name(x.get("name")), "url": normalize_api(x.get("url", "")),
                   "origin": "自建", "keep": bool(x.get("keep", True)),
                   "isAdult": bool(x.get("isAdult", False))}
                  for x in (custom.get("sources") or []) if normalize_api(x.get("url", ""))]
    custom_live = [{"name": clean_name(x.get("name")), "url": normalize_api(x.get("url", "")),
                    "epg": x.get("epg", ""), "origin": "自建",
                    "keep": bool(x.get("keep", True))}
                   for x in (custom.get("liveSources") or []) if normalize_api(x.get("url", ""))]

    seen = set()
    custom_vod = merge_dedupe(custom_vod, seen)
    custom_live = merge_dedupe(custom_live, seen)
    vod_pool = custom_vod + merge_dedupe(vod_pool, seen)
    live_pool = custom_live + merge_dedupe(live_pool, seen)
    log("  去重后 点播 %d / 直播 %d" % (len(vod_pool), len(live_pool)))

    if args.no_probe:
        for x in vod_pool + live_pool:
            x["_probe"] = {"ok": True, "ms": 0, "http": 0, "reason": "跳过测活"}
            x["_publish"] = x["url"]
    else:
        log("[2/4] 实测存活（并发 %d / 超时 %ds）" % (WORKERS, TIMEOUT))
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            jobs = {}
            for x in vod_pool:
                jobs[pool.submit(probe_vod, x["url"])] = x
            for x in live_pool:
                jobs[pool.submit(resolve_live, x["url"], prefixes)] = x
            for fut in as_completed(jobs):
                item = jobs[fut]
                try:
                    res = fut.result()
                except Exception as e:  # noqa: BLE001
                    res = {"ok": False, "ms": 0, "http": 0, "reason": str(e)[:60]}
                if isinstance(res, tuple):
                    item["_publish"], item["_probe"] = res
                else:
                    item["_publish"] = item["url"]
                    item["_probe"] = res

    def rank(item):
        p = item["_probe"]
        if item.get("keep"):
            return (-2, p["ms"])          # 自建源永远置顶
        return (0 if p["ok"] else 1, p["ms"])

    vod_sorted = sorted(vod_pool, key=rank)
    live_sorted = sorted(live_pool, key=rank)
    vod_alive = [x for x in vod_sorted if x["_probe"]["ok"] or x.get("keep")]
    live_alive = [x for x in live_sorted if x["_probe"]["ok"] or x.get("keep")]
    log("  可用 点播 %d / 直播 %d" % (len(vod_alive), len(live_alive)))

    log("[3/4] 生成订阅")
    def to_source(x):
        return {
            "name": x.get("name") or origin_of(x["url"]),
            "url": x["url"],
            "detail": origin_of(x["url"]),
            "isAdult": bool(x.get("isAdult", False)),
        }

    def to_live(x):
        e = {"name": x.get("name") or origin_of(x["url"]),
             "url": x.get("_publish") or x["url"]}
        if x.get("epg"):
            e["epg"] = x["epg"]
        return e

    sources = [to_source(x) for x in vod_alive[:args.max]]
    lives = [to_live(x) for x in live_alive[:MAX_LIVE]]

    # 熔断保护：上游整体抖动时不要用过小的结果覆盖已发布的配置
    prev = load_json(os.path.join(ROOT, "config.json"), {})
    prev_count = len(prev.get("sources") or [])
    if not sources:
        log("!! 本次未取到任何点播源，判定上游异常，保留现有 config.json 不变")
        return 2
    if prev_count >= 6 and len(sources) < prev_count * 0.5:
        log("!! 点播源数量骤降 %d -> %d，判定异常，保留现有 config.json 不变"
            % (prev_count, len(sources)))
        return 2

    # 只有源集合真的变化时才更新产物，避免每天产生只有时间戳变化的水提交
    # 用排序后的集合比对：延迟排序每次不同，但内容相同就不该算变化
    # 直播源用规范化后的原始地址，避免镜像切换被误判
    prev_sig = [sorted(s.get("url") for s in (prev.get("sources") or [])),
                sorted(canonical(l.get("url", "")) for l in (prev.get("liveSources") or []))]
    new_sig = [sorted(s["url"] for s in sources),
               sorted(canonical(x["url"]) for x in live_alive[:MAX_LIVE])]
    unchanged = bool(prev.get("sources")) and prev_sig == new_sig

    config = {
        "name": "我的影视源 · 每日自动更新",
        "version": 2,
        "updated_at": prev.get("updated_at", started.isoformat(timespec="seconds"))
        if unchanged else started.isoformat(timespec="seconds"),
        "sources": sources,
        "liveSources": lives,
    }
    write_json(os.path.join(ROOT, "config.json"), config)

    with open(os.path.join(ROOT, "vod.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(s["url"] for s in sources) + "\n")

    if unchanged:
        log("  源集合与上一版一致，跳过状态文件重写")
    else:
        # 全量备份：包含未通过测活的条目，供设备端或人工兜底
        full = dict(config, name="我的影视源 · 全量(含未验证)",
                    sources=[to_source(x) for x in vod_sorted],
                    liveSources=[to_live(x) for x in live_sorted])
        write_json(os.path.join(DIST_DIR, "config-full.json"), full)
        write_json(os.path.join(DIST_DIR, "sources.json"), sources)
        status = {
            "checked_at": started.isoformat(timespec="seconds"),
            "vod": [{"name": x.get("name") or origin_of(x["url"]), "url": x["url"],
                     "origin": x.get("origin", ""), **x["_probe"]} for x in vod_sorted],
            "live": [{"name": x.get("name") or origin_of(x["url"]), "url": x["url"],
                      "published": x.get("_publish", ""),
                      "origin": x.get("origin", ""), **x["_probe"]} for x in live_sorted],
            "errors": errors,
            "summary": {
                "vod_total": len(vod_pool), "vod_alive": len(vod_alive),
                "vod_published": len(sources),
                "live_total": len(live_pool), "live_alive": len(live_alive),
                "live_published": len(lives),
                "duration_sec": int((now_cst() - started).total_seconds()),
            },
        }
        write_json(os.path.join(DIST_DIR, "status.json"), status)

    # 能真实搜到片的子集（受 Cloudflare 人机校验影响的站点会被排除，仅供参考）
    # 源集合没变时也补写一次，避免新文件因幂等判断而永远不生成
    cn_path = os.path.join(DIST_DIR, "config-cn.json")
    cn_sources = [to_source(x) for x in vod_alive
                  if x["_probe"].get("search_ok")][:args.max]
    if len(cn_sources) >= 3 and (not unchanged or not os.path.exists(cn_path)):
        write_json(cn_path, dict(config, name="我的影视源 · 实测可搜索子集",
                                 sources=cn_sources))
        log("  可搜索子集: %d 条" % len(cn_sources))

    # TVBox / 影视仓格式（sites/lives 结构），与 LibreTV 格式并存、互不影响
    tvbox_path = os.path.join(DIST_DIR, "tvbox.json")
    if not unchanged or not os.path.exists(tvbox_path):
        write_json(tvbox_path, build_tvbox(sources, lives, config["updated_at"]))
        log("  TVBox 配置: 站点 %d / 直播 %d" % (len(sources), len(lives)))

    log("[4/4] 完成：点播 %d 条 / 直播 %d 条 / 耗时 %ds%s"
        % (len(sources), len(lives),
           int((now_cst() - started).total_seconds()),
           "（无变化）" if unchanged else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
