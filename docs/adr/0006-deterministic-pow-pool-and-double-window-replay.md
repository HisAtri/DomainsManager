# ADR-0006：Deterministic PoW 预生成池、快路径验签与双时间窗口防重放

- 状态：已采纳
- 日期：2026-12-28
- 关联决策：[ADR-0005](0005-pow-rate-limiting-layer-and-header-transport.md)

## 背景

在 ADR-0005 将 PoW 提升为所有高成本反机器人入口的前置速率限制层后，传统非确定性模式（`key_prefix="00"`）在高并发校验或受攻击时存在两个性能瓶颈：

1. **校验端同步/线程池 PBKDF2 成本**：每次验证均需重算一次高迭代 `PBKDF2/SHA-256`（如 `hard=15000`），高负载下易放大 CPU 尖峰。
2. **客户端求解耗时抖动大**：固定前导零匹配呈几何分布，偶发长尾卡顿影响正常用户体验。
3. **无 Redis 轻量部署的内存防重放清理开销**：原 `dict` 需定期全表扫描淘汰过期项。

## 决策

1. **Deterministic 预生成池 + 两阶段签名**
   - 预生成阶段（后台单任务小批量平滑执行）：使用 Python 标准库 `hashlib.pbkdf2_hmac("sha256", ...)`（底层走 OpenSSL C 实现并释放 GIL）生成随机 `(salt, nonce, counter)`，计算 `derived_key`、16 字节 `key_prefix` 与派生键签名 `key_signature = HMAC(key_secret, derived_key)`。
   - 池内仅常驻精简结构 `(algorithm, cost, key_length, salt, nonce, key_prefix, key_signature)`，不保存 `counter` 与 `derived_key`，也不绑定时间戳与 `operation`，因此未下发前永久有效且跨操作通用。
   - 难度控制拆分为低固定 `cost=1000` 与分级 `counter` 上界（`easy=150` / `medium=600` / `hard=1800`），客户端最大耗时有明确上界且服务端预生成单条仅需亚毫秒级。
   - 下发阶段（`GET /api/v1/anti-bot/pow`）：从池中 `pop()` 一条记录，合并 `expires_at`（300 秒）与 `data={"id": 128-bit hex, "operation": operation}` 后做整包 HMAC 签名下发。
   - 校验阶段（`verify_pow`）：走 `altcha` v2 4a 快路径——仅验证时间戳、整包 HMAC 签名与 `key_signature`（纯 HMAC，微秒级，零 PBKDF2 运算）。

2. **域隔离双密钥派生**
   - 从现有 `DOMAINSMANAGER_JWT_SECRET_KEY` 通过 HMAC-SHA256 分别派生 `challenge_secret` 与 `key_secret`，不新增 `.env` 字段。

3. **池配置与抽空自动回退**
   - 在 `RuntimePolicies` 与后台「安全设置 → 速率限制 → PBKDF2/SHA-256」子区域新增：
     - `pow_pool_size`（默认 `1000`，范围 `0～50000`，`0` 表示关闭预生成）；
     - `pow_pool_refill_threshold_percent`（默认 `60`，合法范围 `0～100` 整数百分比，推荐 `20%～80%`，调整池容量无需联动修改阈值）。
   - 难度变更、关闭 PoW 或容量设为 `0` 时立即清空旧库存并取消旧代次补池任务。
   - 池被抽空时，输出节流 `WARNING` 告警（每 60 秒最多一次），临时回退为下发传统非确定性挑战（下发零 PBKDF2，校验在工作线程走 `altcha` 4b 慢路径），同时后台单任务平滑限速补充，避免攻击者狂刷下发接口把 CPU 压力转嫁到预生成端。

4. **双时间窗口（Double-Bucket）内存防重放**
   - `MemoryRateLimitStore.consume_once` 改为按命名空间维护 `current` / `previous` 双集合，每经 `window_seconds` 直接 `O(1)` 轮换丢弃过期旧集合，保障每条 ID 至少保留 `window_seconds`、至多保留 `2 * window_seconds`；32 位 hex ID 压缩为 16 字节 `bytes` 存储。
   - 多实例启用 Redis 时继续沿用 `RedisRateLimitStore.consume_once`（`SET NX EX`）。

## 后果

- **优点**：热路径校验降为纯 HMAC（微秒级），预生成平滑分摊 OpenSSL 计算成本，客户端求解时间方差显著收敛，内存防重放 `O(1)` 自动回收，前端 `altcha/lib` 求解器零改动兼容。
- **取舍**：多 API Worker 部署时每个进程独立维护一份进程内预生成池，管理员需结合 Worker 数评估内存预算（每 10,000 条约数 MB）。
