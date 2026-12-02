# 📺 我的影视源 · 自动更新库

一个放在 GitHub 上的「源中转仓」：把多个仍在维护的公开视频源聚合成一份订阅文件，每天自动抓取 + 实测存活 + 剔除死链。
手机、电视上的播放器只要订阅**一个链接**，就能拿到最新可用的源，不用手动折腾。

- 点播源：苹果 CMS V10 采集接口，聚合上游每日测活结果后**本机再实测一遍**
- 直播源：m3u / txt 列表，自动挑选国内可访问的镜像（jsDelivr → 加速前缀 → 原始地址）
- 自建源：你自己上传的源写在 `sources/custom.json`，**永远置顶且不会被自动剔除**

---

## 一、订阅地址

仓库：`https://github.com/DxMax7010/zhixiangxuezhang-tv`（Public）

| 优先级 | 方式 | 地址 | 实测情况（2026-12-02） |
| --- | --- | --- | --- |
| ① 首选 | ghfast 加速 | `https://ghfast.top/https://raw.githubusercontent.com/DxMax7010/zhixiangxuezhang-tv/main/config.json` | 0.8s，内容最新，国内最稳 |
| ② 备选 | GitHub 原始 | `https://raw.githubusercontent.com/DxMax7010/zhixiangxuezhang-tv/main/config.json` | 时通时断，通时也要 10s+ |
| ③ 兜底 | jsDelivr | `https://cdn.jsdelivr.net/gh/DxMax7010/zhixiangxuezhang-tv@main/config.json` | **有缓存，实测落后于最新版**，只在前两条都挂时用 |

> **为什么 jsDelivr 排最后**：它按提交缓存 CDN，新内容要等缓存过期（可达数小时）才生效。
> 实测同一时刻 jsDelivr 返回旧版（16 个源）、ghfast 返回新版（29 个源）。
> 急着要最新就手动刷新缓存：浏览器打开
> `https://purge.jsdelivr.net/gh/DxMax7010/zhixiangxuezhang-tv@main/config.json`

### 在客户端里填哪里

- **LibreTV / 同类自制播放器（手机、电脑、电视通用）**：设置 → 源管理 → 数据源订阅 →
  粘贴地址 → 订阅。只需要地址，不需要下载文件。
- **支持 m3u 的直播播放器**：填 `dist/live.m3u` 的 ghfast 地址（若存在），或直接用库里某条直播源地址。
- **只认纯文本的客户端**：填 `vod.txt`（一行一个接口），部分自制工具吃这种。
- **TVBox / 影视仓系**：这类客户端吃 `sites/lives` 结构，**不能**直接订阅本库的
  `config.json`；需要的话可另出一份 TVBox 单仓配置（见文末「扩展」）。

> 验证链接是否有效：把地址粘到手机或电脑**浏览器地址栏**回车，
> 能直接显示一大段 JSON（或下载到文件）就说明通，再填进客户端。
> 若浏览器能开、客户端报错，通常是客户端不接受这个格式，而不是网络问题。

---

## 二、文件说明

```
config.json            ← 主订阅文件（LibreTV-SourceList v2），设备填这个
vod.txt                ← 纯接口清单，一行一个地址，兼容只认纯文本的客户端
dist/config-cn.json    ← 「实测能搜到片」的子集，搜索卡顿时换这个
dist/tvbox.json        ← TVBox / 影视仓格式（sites/lives），这类 App 填这个
dist/config-full.json  ← 全量清单，含本次未通过测活的源（备用/手动排查）
dist/status.json       ← 每个源的实测延迟、HTTP 状态、失败原因
dist/sources.json      ← 裸数组格式，兼容部分自制客户端
sources/upstreams.json ← 上游从哪来（改这里就能加减上游）
sources/custom.json    ← 你自己的源（改这里，推送即生效）
scripts/sync.py        ← 抓取 + 测活 + 生成脚本
.github/workflows/sync.yml ← 每天 04:00 自动跑
```

**两个订阅怎么选**

| 文件 | 内容 | 适合 |
| --- | --- | --- |
| `config.json` | 全部通过端口测活的源（当前 29 个，前 9 个是自建实测源） | 默认用这个，覆盖面最大 |
| `dist/config-cn.json` | 额外通过了「真实关键词搜索」的源（当前 19 个） | 搜索经常转圈超时，想要更快更稳 |

> 自建源来自 `sources/custom.json`，经真实搜索双轮验证后录入，`keep` 默认为 true，
> 即**无论每日测活结果如何都会保留并置顶**。某个自建源彻底失效时，需手动从该文件删掉。

部分采集站有 Cloudflare 人机校验，脚本探测会被拦、浏览器能过，所以子集是保守结果，宁可少收录。

`config.json` 结构（LibreTV-SourceList v2）：

```json
{
  "name": "我的影视源 · 每日自动更新",
  "version": 2,
  "sources":     [{ "name": "某源", "url": "https://x/api.php/provide/vod", "detail": "https://x", "isAdult": false }],
  "liveSources": [{ "name": "某直播", "url": "https://x/list.m3u", "epg": "https://x/epg.xml" }]
}
```

---

## 三、加自己的源

编辑 `sources/custom.json`，提交推送，下一轮同步就会带上（也会立刻触发一次构建）：

```json
{
  "version": 1,
  "sources": [
    { "name": "我的私有源", "url": "https://example.com/api.php/provide/vod" }
  ],
  "liveSources": [
    { "name": "我的直播", "url": "https://example.com/my.m3u" }
  ]
}
```

规则：
- `custom.json` 里的条目**永远保留**，即使某次测活失败也只是排到末尾，不会被删。
- 想删掉就把它从 `custom.json` 里移除并推送。
- 地址必须是公网 `http/https`，内网地址会被客户端过滤。

---

## 四、调整上游

编辑 `sources/upstreams.json`：

```json
{
  "vod":  [{ "name": "上游A", "type": "tvbox",   "url": "https://.../vod.json", "enabled": true }],
  "live": [{ "name": "上游B", "type": "m3u",     "url": "https://.../live.m3u", "epg": "https://...", "enabled": true }],
  "live_mirrors": ["https://ghfast.top/", "https://gh-proxy.com/"]
}
```

`type` 支持：

| type | 适用 |
| --- | --- |
| `tvbox` | TVBox/影视仓 配置，自动提取 `type=1` 的采集接口 |
| `libretv` | LibreTV-SourceList 格式（含 sources / liveSources） |
| `m3u` | 直播列表，直接把地址当直播源发布 |
| `plain` | 一行一个接口地址的纯文本 |

`enabled: false` 可临时停用某个上游，不用删掉。

---

## 五、自动更新怎么跑

1. GitHub Actions 每天北京时间 **04:00** 自动执行，也可在 Actions 页手动 `Run workflow`。
2. 抓上游 → 去重 → 逐条请求 `?ac=list` 实测 → 按延迟排序 → 生成订阅。
3. 结果有变化才提交，没变化不产生空提交。
4. **熔断保护**：如果某次抓到 0 个源，或数量比上一版少一半以上，判定上游异常，**保留旧文件不覆盖**，
   任务标记失败。所以网络抖动不会把你的订阅清空。

测活超时 8 秒、并发 16、失败重试 1 次；总上限 40 个点播源、12 个直播源（可在脚本顶部改）。

> **关于地域差异**：GitHub 的服务器在境外，测活结果和你在国内实测会有出入——有的源在国内慢、
> 在境外通，会被判为可用；反过来也有。实测下来境外视角通常能多出 3~5 个源。
> 如果某个源在你手机上明显拖慢搜索，把它从 `sources/upstreams.json` 对应上游里关掉，
> 或在 `dist/status.json` 里查到它的上游来源后单独排除。想强行保留某个源，写进 `sources/custom.json` 即可。

---

## 六、本地手动跑

```bash
python scripts/sync.py            # 完整同步
python scripts/sync.py --no-probe # 跳过测活，只生成（调试用）
python scripts/sync.py --max 60   # 本次最多发布 60 条
```

需要 Python 3.8+，只用了标准库，无需安装依赖。

---

## 七、TVBox / 影视仓怎么用

这类 App（影视仓、TVBox、喵影视等）只认 `sites/lives` 结构，**不能**填 `config.json`。
本库每天自动额外生成一份 TVBox 单仓配置：

| 方式 | 地址 |
| --- | --- |
| 首选（加速） | `https://ghfast.top/https://raw.githubusercontent.com/DxMax7010/zhixiangxuezhang-tv/main/dist/tvbox.json` |
| 直连 | `https://raw.githubusercontent.com/DxMax7010/zhixiangxuezhang-tv/main/dist/tvbox.json` |
| 兜底 | `https://cdn.jsdelivr.net/gh/DxMax7010/zhixiangxuezhang-tv@main/dist/tvbox.json` |

填法：**设置 → 配置地址 / 接口** → 粘贴 → 确定 → 重启 App（多数版本需要重进一次才加载）。

这份配置的特点：

- `sites` 全部是 `type: 1` 的苹果CMS 接口，**不依赖任何 spider 爬虫**，所以不会出现
  「spider 加载失败」；代价是不能播放需爬虫解析的站点。
- `filterable: 0`：关掉分类筛选。多数采集站不支持，开着反而会让某些版本报错。
- `lives` 是 6 条 m3u，带 EPG。
- 站点 `key` 由域名派生（如 `lzizy1com`），保持稳定，换源不会导致收藏丢失。

> 注意：`建安影视`、`非凡直连` 等少数源是 `http://` 明文地址。Android 9 以上的
> 部分 TVBox 版本默认禁止明文请求，若这几条打不开属正常，其余 `https://` 源不受影响。

---

## 八、常见问题

**Q：设备提示拉取失败 / 一片空白？**
A：先确认仓库是 **Public**。私有仓库需要 Token，绝大多数播放器不支持。再换表里另外两条地址试。

**Q：源能用但搜索很慢？**
A：死链会拖慢搜索。本库已经每天剔除死链，若某天仍慢，看 `dist/status.json` 里延迟高的条目，
把上游里对应的关掉（`enabled: false`）。

**Q：想换仓库名 / 用户名？**
A：改完记得同步更新 `README` 里的订阅地址，以及在客户端重新订阅。

---

## 九、免责声明

本仓库只做「地址聚合与可用性检测」，**不存储、不上传、不分发任何视频内容**。
所有内容均来自第三方公开接口，版权归原权利人所有。请勿用于商业用途，使用风险自负。

若某个上游不希望被收录，删除 `sources/upstreams.json` 中对应条目即可立即生效。
