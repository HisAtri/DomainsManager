# TLD 协议覆盖与 WHOIS 支持矩阵

本文档用于集中管理全量 IANA 在用（Active）TLD 的查询协议覆盖状态，将所有 TLD 划分为四大类：
1. **RDAP 全覆盖的 TLD**（无需开发 WHOIS 解析器）
2. **已完成 WHOIS 支持的 TLD**（项目内置 `WhoisProfile`）
3. **需要 WHOIS 支持的 TLD**（无 RDAP、IANA 登记了权威 WHOIS 服务器，按常见/通用程度分梯队排序并附实测可用性）
4. **无法支持的 TLD**（既无 RDAP，也无 IANA 公开 WHOIS 服务器）

## 数据基准与探测说明

- **IANA Root Zone Database**：`https://www.iana.org/domains/root/db`（统计所有 `Active` 状态 TLD）
- **IANA RDAP Bootstrap**：`https://data.iana.org/rdap/dns.json`（发布时间：`2026-12-02T20:00:03Z`）
- **WHOIS 服务器来源**：统一通过项目自身的 `IanaWhoisClient` 直接查询 `whois.iana.org:43` 的 `refer:` 字段获取，**不采用**系统 `whois` CLI 的静态内置表（多个 ccTLD 注册局已迁移服务器，例如 `.dk` → `whois.punktum.dk`、`.tr` → `whois.trabis.gov.tr`、`.ie` → `whois.weare.ie`、`.nz` → `whois.irs.net.nz`、`.vc`/`.gi` → `whois.identitydigital.services`）。
- **可用性实测**：2026-12-26 对全部 IANA 登记的 WHOIS 主机执行 DNS 解析 + TCP 43 连通性 + 协议查询实测（单主机串行防限流，超时 8s 并对瞬时超时/重置自动重试一次）。
- **本轮复测**：2026-12-28 直接查询十一个新增 ASCII 后缀的注册记录；`.ee` 初次查询超时，随后复测取得注册与未注册报文；`.澳門` 已取得注册及未注册响应。统计以本轮结果修正，历史耗时仍为 2026-12-26 测量值。
- **相关文档**：开发新 Profile 请参阅 [ccTLD WHOIS Profile 扩展指南](./whois-profiles.md) 与 [基于 IANA WHOIS 的注册局端点发现设计](./iana-whois-endpoint-discovery-design.md)。

## 全量总览

| 类别 | TLD 数量 | 构成说明 |
| --- | ---: | --- |
| **1. RDAP 全覆盖** | **1205** | 1123 个 Active gTLD + 82 个 Active ccTLD（76 ASCII + 6 IDN）；其中 9 个 ccTLD 同时配有 WHOIS Profile 降级 |
| **2. 已做 WHOIS 支持（无 RDAP）** | **70** | 47 个 ASCII TLD（含 `.edu`）+ 23 个 IDN ccTLD（加上 9 个 RDAP 重叠 ccTLD，项目共内置 **55 个 Profile / 79 个 TLD / 81 个注册后缀**） |
| **3. 需要 WHOIS 支持** | **90** | 68 个 ASCII ccTLD + 22 个 IDN ccTLD；实测：**60 可用**、**3 受限/异常**、**27 暂时不可用** |
| **4. 无法支持（无 RDAP 且无 WHOIS）** | **69** | 58 个 ASCII ccTLD + 10 个 IDN ccTLD + 1 个 gTLD（`.mil`） |
| **合计（可注册类 Active TLD）** | **1434** | 另有 1 个 Special Use（`.arpa`）及 9 个非活跃 ccTLD（`Eligible`/`Retired`）不计入 |

---

## 一、RDAP 全覆盖的 TLD

当前共 **1205 个** Active TLD 已进入 IANA RDAP Bootstrap，系统默认优先通过 RDAP 查询与解析，无需额外编写 WHOIS Profile。

### 1.1 gTLD（1123 / 1125）

所有 ICANN 签约 gTLD（共 **1123 个**，含 `.com`、`.net`、`.org`、`.info`、`.biz`、`.xyz`、`.app`、`.dev` 等传统与新通用顶级域）均已由 RDAP 全覆盖。
仅有的 2 个例外为美国特定用途的赞助/受限 gTLD：`.edu`（已支持 WHOIS，归入第二章）与 `.mil`（无 RDAP 且无 WHOIS，归入第四章）。

### 1.2 ccTLD（82 个：76 ASCII + 6 IDN）

- **ASCII ccTLD（76 个）**（带 `*` 表示项目同时内置了 WHOIS Profile 作为降级）：

  `.ad`、`.ai`、`.ar`、`.as`、`.au`*、`.bh`、`.bm`、`.br`*、`.ca`*、`.cc`*、`.cm`、`.cr`、`.cv`、`.cx`、`.cz`、`.ec`、`.fi`、`.fj`、`.fm`、`.fo`、`.fr`*、`.gd`、`.gf`、`.gs`、`.gy`、`.hn`、`.ht`、`.id`、`.in`*、`.is`、`.ke`、`.kg`、`.kr`、`.ky`、`.lb`、`.ly`、`.mg`、`.ml`、`.mq`、`.ms`、`.mu`、`.na`、`.nf`、`.ng`、`.nl`*、`.no`、`.pg`、`.pl`*、`.pm`、`.pn`、`.pr`、`.pw`、`.re`、`.rw`、`.sc`、`.sd`、`.sg`、`.si`、`.sn`、`.sr`、`.ss`、`.tf`、`.th`、`.to`、`.tv`、`.tw`*、`.tz`、`.ua`、`.uk`、`.uz`、`.vg`、`.vi`、`.wf`、`.ye`、`.yt`、`.zm`

- **IDN ccTLD（6 个）**：

  `xn--3e0b707e`（.한국）、`xn--clchc0ea0b2g2a9gcd`（.சிங்கப்பூர்）、`xn--kpry57d`（.台灣）、`xn--mgbcpq6gpa1a`（البحرين.）、`xn--o3cw4h`（.ไทย）、`xn--yfro4i67o`（.新加坡）

---

## 二、已做 WHOIS 支持的 TLD

注册入口位于 [`domainsmanager_lookup/_internal/whois_profiles/defaults.py`](../domainsmanager_lookup/_internal/whois_profiles/defaults.py)，当前共内置 **55 个 Profile**（覆盖 **79 个 TLD / 81 个注册后缀**）。

### 2.1 无 RDAP、依赖 WHOIS 的 TLD（70 个：47 ASCII + 23 IDN）

| TLD | 命中 Profile | IANA 权威 WHOIS 服务器 | 实测状态 | 实测说明 | Profile 实现 |
| --- | --- | --- | --- | --- | --- |
| `.lv` | `lv` | `whois.nic.lv` | ✅ 可用 | 注册记录及空闲状态已实测；不把 WHOIS 数据更新时间当作域名更新时间 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.bg` | `bg` | `whois.register.bg` | ✅ 可用 | 已实测注册记录、空闲状态及名称服务器段 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.mo` | `mo` | `whois.monic.mo` | ✅ 可用 | 已实测注册记录、未注册响应及名称服务器段 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `xn--mix891f`（.澳門） | `mo`（复用） | `whois.monic.mo` | ✅ 可用 | 已实测注册及未注册响应；优先读取 Punycode 域名 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.md` | `md` | `whois.nic.md` | ✅ 可用 | 已实测注册记录及未注册响应 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.ci` | `ci` | `whois.nic.ci` | ✅ 可用 | 已实测注册记录及未注册响应 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.mk` | `mk` | `whois.marnet.mk` | ✅ 可用 | 已实测注册记录及未注册响应 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.mc` | `mc` | `whois.nic.mc` | ✅ 可用 | 已实测注册记录及未注册响应 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.bo` | `bo` | `whois.nic.bo` | ✅ 可用 | 已实测注册记录；空闲域名响应含糊，归为未知 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.sm` | `sm` | `whois.nic.sm` | ✅ 可用 | 已实测注册记录及未注册响应 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.tc` | `tc` | `whois.nic.tc` | ✅ 可用 | 已实测注册记录及未注册响应 | [`regional.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/regional.py) |
| `.ee` | `ee` | `whois.tld.ee` | ✅ 可用 | 复测取得注册记录及未注册响应；初次查询超时 | [`ee.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ee.py) |
| `.ac` | `ac` | `whois.nic.ac` | ✅ 可用 | 实测响应正常（457ms） | [`ac.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ac.py) |
| `.ae` | `ae` | `whois.aeda.net.ae` | ✅ 可用 | 实测响应正常（344ms） | [`ae.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ae.py) |
| `.at` | `at` | `whois.nic.at` | ✅ 可用 | 实测响应正常（527ms） | [`at.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/at.py) |
| `.be` | `be` | `whois.dns.be` | ✅ 可用 | 实测响应正常（503ms） | [`be.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/be.py) |
| `.cl` | `cl` | `whois.nic.cl` | ✅ 可用 | 实测响应正常（1046ms） | [`cl.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/cl.py) |
| `.cn` | `cn` | `whois.cnnic.cn` | ✅ 可用 | 实测响应正常（123ms） | [`cn.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/cn.py) |
| `.co` | `co` | `whois.registry.co` | ✅ 可用 | 实测响应正常（786ms） | [`co.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/co.py) |
| `.de` | `de` | `whois.denic.de` | ✅ 可用 | 实测响应正常（829ms） | [`de.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/de.py) |
| `.dk` | `dk` | `whois.punktum.dk` | ✅ 可用 | 实测响应正常（736ms） | [`dk.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/dk.py) |
| `.do` | `do` | `whois.nic.do` | ✅ 可用 | 实测响应正常（1159ms） | [`do.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/do.py) |
| `.edu` | `edu` | `whois.educause.edu` | ✅ 可用 | 实测响应正常（915ms） | [`edu.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/edu.py) |
| `.eu` | `eu` | `whois.eu` | ✅ 可用 | 实测响应正常（725ms） | [`eu.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/eu.py) |
| `.gg` | `gg` | `whois.gg` | ✅ 可用 | 实测响应正常（920ms） | [`gg.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/gg.py) |
| `.hk` | `hk` | `whois.hkirc.hk` | ✅ 可用 | 实测响应正常（867ms） | [`hk.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/hk.py) |
| `.hu` | `hu` | `whois.nic.hu` | ✅ 可用 | 实测响应正常（884ms） | [`hu.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/hu.py) |
| `.ie` | `ie` | `whois.weare.ie` | ✅ 可用 | 实测响应正常（1126ms） | [`ie.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ie.py) |
| `.il` | `il` | `whois.isoc.org.il` | ✅ 可用 | 实测响应正常（2386ms） | [`il.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/il.py) |
| `.im` | `im` | `whois.nic.im` | ✅ 可用 | 实测响应正常（1081ms） | [`im.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/im.py) |
| `.io` | `io` | `whois.nic.io` | ✅ 可用 | 实测响应正常（446ms） | [`io.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/io.py) |
| `.it` | `it` | `whois.nic.it` | ✅ 可用 | 实测响应正常（843ms） | [`it.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/it.py) |
| `.je` | `je` | `whois.je` | ✅ 可用 | 实测响应正常（978ms） | [`je.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/je.py) |
| `.jp` | `jp` | `whois.jprs.jp` | ✅ 可用 | 实测响应正常（388ms） | [`jp.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/jp.py) |
| `.me` | `me` | `whois.nic.me` | ✅ 可用 | 实测响应正常（454ms） | [`me.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/me.py) |
| `.mx` | `mx` | `whois.mx` | ✅ 可用 | 实测响应正常（505ms） | [`mx.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/mx.py) |
| `.my` | `my` | `whois.mynic.my` | ✅ 可用 | 实测响应正常（1969ms） | [`my.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/my.py) |
| `.nu` | `nu` | `whois.iis.nu` | ✅ 可用 | 实测响应正常（1060ms） | [`nu.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/nu.py) |
| `.nz` | `nz` | `whois.irs.net.nz` | ✅ 可用 | 实测响应正常（793ms） | [`nz.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/nz.py) |
| `.ru` | `ru` | `whois.tcinet.ru` | ✅ 可用 | 实测响应正常（933ms） | [`ru.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ru.py) |
| `.sa` | `sa` | `whois.nic.net.sa` | ✅ 可用 | 实测响应正常（2348ms） | [`sa.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/sa.py) |
| `.se` | `se` | `whois.iis.se` | ✅ 可用 | 实测响应正常（897ms） | [`se.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/se.py) |
| `.sh` | `sh` | `whois.nic.sh` | ✅ 可用 | 实测响应正常（1082ms） | [`sh.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/sh.py) |
| `.sk` | `sk` | `whois.sk-nic.sk` | ✅ 可用 | 实测响应正常（1439ms） | [`sk.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/sk.py) |
| `.su` | `ru`（复用） | `whois.tcinet.ru` | ✅ 可用 | 实测响应正常（438ms） | [`ru.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ru.py) |
| `.tr` | `tr` | `whois.trabis.gov.tr` | ✅ 可用 | 实测响应正常（1014ms） | [`tr.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/tr.py) |
| `.us` | `us` | `whois.nic.us` | ✅ 可用 | 实测响应正常（580ms） | [`us.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/us.py) |
| `.ws` | `ws` | `whois.website.ws` | ✅ 可用 | 实测响应正常（948ms） | [`ws.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ws.py) |
| `xn--2scrj9c`（.ಭಾರತ） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（365ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--3hcrj9c`（.ଭାରତ） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（351ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--45br5cyl`（.ভাৰত） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（362ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--45brj9c`（.ভারত） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（366ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--e1a4c`（.ею） | `eu`（复用） | `whois.eu` | ✅ 可用 | 实测响应正常（441ms） | [`eu.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/eu.py) |
| `xn--fiqs8s`（.中国） | `cn`（复用） | `whois.cnnic.cn` | ✅ 可用 | 实测响应正常（107ms） | [`cn.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/cn.py) |
| `xn--fiqz9s`（.中國） | `cn`（复用） | `whois.cnnic.cn` | ✅ 可用 | 实测响应正常（106ms） | [`cn.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/cn.py) |
| `xn--fpcrj9c3d`（.భారత్） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（368ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--gecrj9c`（.ભારત） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（355ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--h2breg3eve`（.भारतम्） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（369ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--h2brj9c`（.भारत） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（380ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--h2brj9c8c`（.भारोत） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（367ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--j6w193g`（.香港） | `hk`（复用） | `whois.hkirc.hk` | ✅ 可用 | 实测响应正常（376ms） | [`hk.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/hk.py) |
| `xn--kprw13d`（.台湾） | `tw`（复用） | `whois.twnic.net.tw` | ✅ 可用 | 实测响应正常（831ms） | [`tw.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/tw.py) |
| `xn--mgbbh1a`（بارت.） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（370ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--mgbbh1a71e`（بھارت.） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（362ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--mgbgu82a`（ڀارت.） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（368ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--p1ai`（.рф） | `ru`（复用） | `whois.tcinet.ru` | ✅ 可用 | 实测响应正常（486ms） | [`ru.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ru.py) |
| `xn--qxa6a`（.ευ） | `eu`（复用） | `whois.eu` | ✅ 可用 | 实测响应正常（492ms） | [`eu.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/eu.py) |
| `xn--rvc1e0am3e`（.ഭാരതം） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（361ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--s9brj9c`（.ਭਾਰਤ） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（364ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `xn--xkc2dl3a5ee0h`（.இந்தியா） | `in`（复用） | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（369ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |

### 2.2 已支持 RDAP、同时保留 WHOIS Profile 降级的 ccTLD（9 个）

| TLD | IANA 权威 WHOIS 服务器 | 实测状态 | 实测说明 | Profile 实现 |
| --- | --- | --- | --- | --- |
| `.au` | `whois.auda.org.au` | ✅ 可用 | 实测响应正常（975ms） | [`au.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/au.py) |
| `.br` | `whois.registro.br` | ✅ 可用 | 实测响应正常（1114ms） | [`br.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/br.py) |
| `.ca` | `whois.cira.ca` | ✅ 可用 | 实测响应正常（784ms） | [`ca.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/ca.py) |
| `.cc` | `ccwhois.verisign-grs.com` | ✅ 可用 | 实测响应正常（602ms） | [`cc.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/cc.py) |
| `.fr` | `whois.nic.fr` | ✅ 可用 | 实测响应正常（946ms） | [`fr.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/fr.py) |
| `.in` | `whois.nixiregistry.in` | ✅ 可用 | 实测响应正常（1115ms） | [`in_.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/in_.py) |
| `.nl` | `whois.domain-registry.nl` | ✅ 可用 | 实测响应正常（903ms） | [`nl.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/nl.py) |
| `.pl` | `whois.dns.pl` | ✅ 可用 | 实测响应正常（748ms） | [`pl.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/pl.py) |
| `.tw` | `whois.twnic.net.tw` | ✅ 可用 | 实测响应正常（1807ms） | [`tw.py`](../domainsmanager_lookup/_internal/whois_profiles/builtin/tw.py) |

---

## 三、需要 WHOIS 支持的 TLD（共 90 个）

以下 TLD 均**尚不支持 RDAP**、**项目未实现 Profile**，且在 `whois.iana.org` 中登记了权威 `refer:` WHOIS 服务器。
表格按 **常见/通用程度与业务价值** 分为 P0～P3 四个梯队排序，并附上实测可用性。
*(原 P0 中 24 个可用 TLD 及 6 组 23 个同源复用 TLD 已全部实现并移入第二章。)*

### 3.1 P0 — 待观察（当前接入受限 / 暂时不可用）（5 个）

原 P0 梯队中 24 个实测可用 TLD 已全部完成支持，剩余 5 个因注册局策略或网络问题暂时跳过。

| 序号 | TLD | IANA 权威 WHOIS 服务器 | 实测状态 | 备注 / 实测详情 |
| ---: | --- | --- | --- | --- |
| 1 | `.es` | `whois.nic.es` | ⏳ 暂时不可用 | Red.es 43 端口仅限白名单 IP，公网直连超时（8s） |
| 2 | `.ch` | `whois.nic.ch` | ⚠️ 接入受限 | 43 端口明确拒绝公开查询（SWITCH 要求使用 Web WHOIS） |
| 3 | `.pt` | `whois.dns.pt` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 4 | `.ro` | `whois.rotld.ro` | ⏳ 暂时不可用 | 实测 DNS 解析超时（6s），建议复测 |
| 5 | `.li` | `whois.nic.li` | ⚠️ 接入受限 | 43 端口明确拒绝公开查询（SWITCH 要求使用 Web WHOIS） |

### 3.2 P1 — 重要区域 ccTLD 与常见替代后缀（24 个）

下一阶段优先扩展目标（已完成中文/俄语/欧盟同源 IDN 及 `.su` 的快速复用）。

| 序号 | TLD | IANA 权威 WHOIS 服务器 | 实测状态 | 备注 / 实测详情 |
| ---: | --- | --- | --- | --- |
| 1 | `.lt` | `whois.domreg.lt` | ✅ 可用 | 实测响应正常（851ms） |
| 2 | `.hr` | `whois.dns.hr` | ✅ 可用 | 实测响应正常（1201ms） |
| 3 | `.rs` | `whois.rnids.rs` | ✅ 可用 | 实测响应正常（881ms） |
| 4 | `.lu` | `whois.dns.lu` | ✅ 可用 | 实测响应正常（561ms） |
| 5 | `.by` | `whois.cctld.by` | ✅ 可用 | 实测响应正常（1033ms） |
| 6 | `.kz` | `whois.nic.kz` | ✅ 可用 | 实测响应正常（844ms） |
| 7 | `.pe` | `kero.yachay.pe` | ✅ 可用 | 实测响应正常（1642ms） |
| 8 | `.uy` | `whois.nic.org.uy` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 9 | `.ve` | `whois.nic.ve` | ✅ 可用 | 实测响应正常（2161ms） |
| 10 | `.pk` | `whois.pknic.net.pk` | ✅ 可用 | 实测响应正常（620ms） |
| 11 | `.ir` | `whois.nic.ir` | ✅ 可用 | 实测响应正常（1091ms） |
| 12 | `.ma` | `whois.registre.ma` | ✅ 可用 | 实测响应正常（1063ms） |
| 13 | `.tn` | `whois.ati.tn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 14 | `.qa` | `whois.registry.qa` | ✅ 可用 | 实测响应正常（1242ms） |
| 15 | `.om` | `whois.registry.om` | ✅ 可用 | 实测响应正常（353ms） |
| 16 | `.jo` | `whois.nic.net.jo` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 17 | `.ag` | `whois.nic.ag` | ⏳ 暂时不可用 | 实测 `whois.nic.ag` DNS 解析失败（NXDOMAIN） |
| 18 | `.la` | `whois.nic.la` | ✅ 可用 | 实测响应正常（1227ms） |
| 19 | `.vc` | `whois.identitydigital.services` | ✅ 可用 | 已迁移至 `whois.identitydigital.services`（旧工具常内置 `whois2.afilias-grs.net`）；实测响应正常（406ms） |
| 20 | `.tk` | `whois.dot.tk` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 21 | `.gi` | `whois.identitydigital.services` | ✅ 可用 | 已迁移至 `whois.identitydigital.services`（旧工具常内置 `whois2.afilias-grs.net`）；实测响应正常（457ms） |
| 22 | `.mn` | `whois.nic.mn` | ✅ 可用 | 实测响应正常（1728ms） |
| 23 | `.sx` | `whois.sx` | ✅ 可用 | 实测响应正常（745ms） |
| 24 | `.gl` | `whois.nic.gl` | ✅ 可用 | 实测响应正常（877ms） |

### 3.3 P2 — 中等常见区域 ccTLD（39 个）

具有公开 WHOIS 服务器的其余区域性 ASCII ccTLD。

| 序号 | TLD | IANA 权威 WHOIS 服务器 | 实测状态 | 备注 / 实测详情 |
| ---: | --- | --- | --- | --- |
| 1 | `.am` | `whois.amnic.net` | ✅ 可用 | 实测响应正常（611ms） |
| 2 | `.ge` | `whois.nic.ge` | ✅ 可用 | 实测响应正常（997ms） |
| 3 | `.ax` | `whois.ax` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 4 | `.dm` | `whois.dmdomains.dm` | ✅ 可用 | 实测响应正常（990ms） |
| 5 | `.aw` | `whois.nic.aw` | ✅ 可用 | 实测响应正常（483ms） |
| 6 | `.bd` | `whois.btcl.net.bd` | ⚠️ 服务异常 | 43 端口连通但返回 `Error: Invalid API response` |
| 7 | `.bn` | `whois.bnnic.bn` | ✅ 可用 | 实测响应正常（226ms） |
| 8 | `.mm` | `whois.registry.gov.mm` | ✅ 可用 | 实测响应正常（455ms） |
| 9 | `.dz` | `whois.nic.dz` | ✅ 可用 | 实测响应正常（1155ms） |
| 10 | `.iq` | `whois.cmc.iq` | ⏳ 暂时不可用 | 实测 `whois.cmc.iq` DNS 解析失败（NXDOMAIN） |
| 11 | `.sy` | `whois.tld.sy` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 12 | `.af` | `whois.nic.af` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 13 | `.gh` | `whois.nic.gh` | ✅ 可用 | 实测响应正常（1018ms） |
| 14 | `.ug` | `whois.co.ug` | ✅ 可用 | 实测响应正常（1111ms） |
| 15 | `.bw` | `whois.nic.net.bw` | ✅ 可用 | 实测响应正常（1016ms） |
| 16 | `.mz` | `whois.nic.mz` | ✅ 可用 | 实测响应正常（1776ms） |
| 17 | `.bf` | `whois.registre.bf` | ✅ 可用 | 实测响应正常（986ms） |
| 18 | `.bj` | `whois.nic.bj` | ✅ 可用 | 实测响应正常（1120ms） |
| 19 | `.mr` | `whois.nic.mr` | ✅ 可用 | 实测响应正常（2779ms） |
| 20 | `.mw` | `whois.nic.mw` | ✅ 可用 | 实测响应正常（2630ms） |
| 21 | `.ls` | `whois.nic.ls` | ✅ 可用 | 实测响应正常（1409ms） |
| 22 | `.so` | `whois.nic.so` | ✅ 可用 | 实测响应正常（733ms） |
| 23 | `.st` | `whois.nic.st` | ✅ 可用 | 实测响应正常（917ms） |
| 24 | `.tg` | `whois.nic.tg` | ✅ 可用 | 实测响应正常（1592ms） |
| 25 | `.bi` | `whois1.nic.bi` | ✅ 可用 | 实测响应正常（802ms） |
| 26 | `.gn` | `whois.ande.gov.gn` | ✅ 可用 | 实测响应正常（2113ms） |
| 27 | `.td` | `whois.nic.td` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 28 | `.cf` | `whois.dot.cf` | ⏳ 暂时不可用 | TCP 43 端口连接被拒绝 |
| 29 | `.gq` | `whois.dominio.gq` | ✅ 可用 | 实测响应正常（1814ms） |
| 30 | `.nc` | `whois.nc` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 31 | `.pf` | `whois.registry.pf` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 32 | `.gp` | `whois.nic.gp` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 33 | `.vu` | `whois.dnrs.vu` | ✅ 可用 | 实测响应正常（574ms） |
| 34 | `.sb` | `whois.nic.net.sb` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 35 | `.ki` | `whois.nic.ki` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 36 | `.kn` | `whois.nic.kn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 37 | `.tl` | `whois.nic.tl` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 38 | `.tm` | `whois.nic.tm` | ✅ 可用 | 实测响应正常（1509ms） |
| 39 | `.hm` | `whois.registry.hm` | ⏳ 暂时不可用 | TCP 43 端口连接被拒绝 |

### 3.4 P3 — 其他语种 IDN ccTLD（22 个）

其余非中文/非欧俄/非印度语种的 IDN ccTLD（按 WHOIS 服务器主机分组排序）。

| 序号 | TLD | IANA 权威 WHOIS 服务器 | 实测状态 | 备注 / 实测详情 |
| ---: | --- | --- | --- | --- |
| 1 | `xn--mgbaam7a8h`（امارات.） | `whois.aeda.net.ae` | ✅ 可用 | 实测响应正常（911ms） |
| 2 | `xn--y9a3aq`（.հայ） | `whois.amnic.net` | ✅ 可用 | 实测响应正常（587ms） |
| 3 | `xn--pgbs0dh`（تونس.） | `whois.ati.tn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 4 | `xn--90ais`（.бел） | `whois.cctld.by` | ✅ 可用 | 实测响应正常（521ms） |
| 5 | `xn--mgbtx2b`（عراق.） | `whois.cmc.iq` | ⏳ 暂时不可用 | 实测 `whois.cmc.iq` DNS 解析失败（NXDOMAIN） |
| 6 | `xn--j1amh`（.укр） | `whois.dotukr.com` | ✅ 可用 | 实测响应正常（623ms） |
| 7 | `xn--90ae`（.бг） | `whois.imena.bg` | ✅ 可用 | 实测响应正常（982ms） |
| 8 | `xn--4dbrk0ce`（ישראל.） | `whois.isoc.org.il` | ✅ 可用 | 实测响应正常（880ms） |
| 9 | `xn--d1alf`（.мкд） | `whois.marnet.mk` | ✅ 可用 | 实测响应正常（709ms） |
| 10 | `xn--l1acc`（.мон） | `whois.mn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| 11 | `xn--mgbx4cd0ab`（مليسيا.） | `whois.mynic.my` | ✅ 可用 | 实测响应正常（367ms） |
| 12 | `xn--lgbbat1ad8j`（الجزائر.） | `whois.nic.dz` | ✅ 可用 | 实测响应正常（554ms） |
| 13 | `xn--mgba3a4f16a`（ایران.） | `whois.nic.ir` | ✅ 可用 | 实测响应正常（582ms） |
| 14 | `xn--80ao21a`（.қаз） | `whois.nic.kz` | ✅ 可用 | 实测响应正常（522ms） |
| 15 | `xn--q7ce6a`（.ລາວ） | `whois.nic.la` | ✅ 可用 | 实测响应正常（391ms） |
| 16 | `xn--mgbah1a3hjkrd`（موريتانيا.） | `whois.nic.mr` | ✅ 可用 | 实测响应正常（1568ms） |
| 17 | `xn--mgberp4a5d4ar`（السعودية.） | `whois.nic.net.sa` | ✅ 可用 | 实测响应正常（761ms） |
| 18 | `xn--ygbi2ammx`（فلسطين.） | `whois.pnina.ps` | ⏳ 暂时不可用 | TCP 43 端口连接被拒绝 |
| 19 | `xn--mgb9awbf`（عمان.） | `whois.registry.om` | ✅ 可用 | 实测响应正常（338ms） |
| 20 | `xn--wgbl6a`（قطر.） | `whois.registry.qa` | ✅ 可用 | 实测响应正常（589ms） |
| 21 | `xn--90a3ac`（.срб） | `whois.rnids.rs` | ✅ 可用 | `.срб`，与 `.rs` 共用 `whois.rnids.rs`（需注意 IDN 查询格式）；实测响应正常（685ms） |
| 22 | `xn--ogbpf8fl`（سورية.） | `whois.tld.sy` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |

### 3.5 WHOIS 暂时不可用 / 接入受限观察清单（共 30 个）

以下条目虽然在 IANA 登记了 `refer:`，但在本次实测中不可直接通过公网 TCP 43 获取数据。开发 Profile 前应先复测或确认注册局政策：

| TLD | IANA 权威 WHOIS 服务器 | 实测状态 | 原因与说明 |
| --- | --- | --- | --- |
| `.af` | `whois.nic.af` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.ag` | `whois.nic.ag` | ⏳ 暂时不可用 | 实测 `whois.nic.ag` DNS 解析失败（NXDOMAIN） |
| `.ax` | `whois.ax` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.cf` | `whois.dot.cf` | ⏳ 暂时不可用 | TCP 43 端口连接被拒绝 |
| `.es` | `whois.nic.es` | ⏳ 暂时不可用 | Red.es 43 端口仅限白名单 IP，公网直连超时（8s） |
| `.gp` | `whois.nic.gp` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.hm` | `whois.registry.hm` | ⏳ 暂时不可用 | TCP 43 端口连接被拒绝 |
| `.iq` | `whois.cmc.iq` | ⏳ 暂时不可用 | 实测 `whois.cmc.iq` DNS 解析失败（NXDOMAIN） |
| `.jo` | `whois.nic.net.jo` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.ki` | `whois.nic.ki` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.kn` | `whois.nic.kn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.nc` | `whois.nc` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.pf` | `whois.registry.pf` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.pt` | `whois.dns.pt` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.ro` | `whois.rotld.ro` | ⏳ 暂时不可用 | 实测 DNS 解析超时（6s），建议复测 |
| `.sb` | `whois.nic.net.sb` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.sy` | `whois.tld.sy` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.td` | `whois.nic.td` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.tk` | `whois.dot.tk` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.tl` | `whois.nic.tl` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.tn` | `whois.ati.tn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `.uy` | `whois.nic.org.uy` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `xn--l1acc`（.мон） | `whois.mn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `xn--mgbtx2b`（عراق.） | `whois.cmc.iq` | ⏳ 暂时不可用 | 实测 `whois.cmc.iq` DNS 解析失败（NXDOMAIN） |
| `xn--ogbpf8fl`（سورية.） | `whois.tld.sy` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `xn--pgbs0dh`（تونس.） | `whois.ati.tn` | ⏳ 暂时不可用 | TCP 43 连接或读取超时（8s） |
| `xn--ygbi2ammx`（فلسطين.） | `whois.pnina.ps` | ⏳ 暂时不可用 | TCP 43 端口连接被拒绝 |
| `.ch` | `whois.nic.ch` | ⚠️ 接入受限 | 43 端口明确拒绝公开查询（SWITCH 要求使用 Web WHOIS） |
| `.li` | `whois.nic.li` | ⚠️ 接入受限 | 43 端口明确拒绝公开查询（SWITCH 要求使用 Web WHOIS） |
| `.bd` | `whois.btcl.net.bd` | ⚠️ 服务异常 | 43 端口连通但返回 `Error: Invalid API response` |

---

## 四、无法支持的 TLD（共 69 个）

以下 Active TLD **既不在 IANA RDAP Bootstrap 中，也在 `whois.iana.org` 中无 `refer:` 指向**（无公开标准端口 43 WHOIS 服务，部分注册局仅提供带验证码的 Web 查询页面或不对公众开放注册）。在注册局上线 RDAP 或公开 WHOIS 之前，系统无法通过标准协议支持。

### 4.1 无 RDAP 且无 WHOIS 的 gTLD（1 个）

- `.mil` — DoD Network Information Center

### 4.2 无 RDAP 且无 WHOIS 的 ASCII ccTLD（58 个）

```text
al, ao, aq, az, ba, bb, bs, bt, bv, bz, cd, cg, ck, cu, cw
cy, dj, eg, er, et, fk, ga, gb, gm, gr, gt, gu, gw, jm, kh
km, kp, kw, lc, lk, lr, mh, mp, mt, mv, ne, ni, np, nr, pa
ph, ps, py, sj, sl, sv, sz, tj, tt, va, vn, za, zw
```

*(其中较常见的国家/地区包括：`.vn` 越南、`.za` 南非、`.gr` 希腊、`.ph` 菲律宾、`.eg` 埃及、`.cy` 塞浦路斯、`.mt` 马耳他、`.lk` 斯里兰卡、`.kw` 科威特、`.pa` 巴拿马、`.bz` 伯利兹、`.lc` 圣卢西亚等；另有 `.bv`、`.sj`、`.gb`、`.kp` 等处于未开放/限制注册状态。)*

### 4.3 无 RDAP 且无 WHOIS 的 IDN ccTLD（10 个）

| Punycode | 显示形式 | 注册局 / 管理机构 |
| --- | --- | --- |
| `xn--54b7fta0cc` | .বাংলা | Posts and Telecommunications Division |
| `xn--fzc2c9e2c` | .ලංකා | LK Domain Registry |
| `xn--mgbai9azgqp6j` | پاکستان. | National Telecommunication Corporation |
| `xn--mgbayh7gpa` | الاردن. | Ministry of Digital Economy and Entrepreneurship (MoDEE) |
| `xn--mgbc0a9azcg` | المغرب. | Agence Nationale de Réglementation des Télécommunications (ANRT) |
| `xn--mgbpl2fh` | سودان. | Sudan Internet Society |
| `xn--node` | .გე | Information Technologies Development Center (ITDC) |
| `xn--qxam` | .ελ | ICS-FORTH GR |
| `xn--wgbh1c` | مصر. | National Telecommunication Regulatory Authority - NTRA |
| `xn--xkc2al3hye2a` | .இலங்கை | LK Domain Registry |

---

## 五、日常维护与更新约定

1. **新增 WHOIS Profile 时**：在 [`domainsmanager_lookup/_internal/whois_profiles/defaults.py`](../domainsmanager_lookup/_internal/whois_profiles/defaults.py) 注册后，将对应 TLD 从本文档**第三章**移入**第二章**，并补充 Profile 文件链接与实测状态。
2. **IANA RDAP 更新时**：定期核对 `https://data.iana.org/rdap/dns.json`。若有 ccTLD 新上线 RDAP：
   - 原属第三章/第四章的，直接移入**第一章**；
   - 原属第二章 2.1 的，移入**第二章 2.2**（保留 WHOIS Profile 作为 RDAP 降级能力）。
3. **WHOIS 服务器变更或恢复时**：系统运行时以 `whois.iana.org:43` 的 `refer:` 动态发现为准（缓存 7 天）；定期对**第 3.5 节观察清单**执行连通性复测，恢复可用后更新状态并纳入开发排期。
