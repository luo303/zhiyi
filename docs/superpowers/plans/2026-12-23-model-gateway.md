# Embedding 与 BYOK 模型网关 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 提供部署级 Embedding 与用户生成模型配置的安全后端边界，在模型桩和显式能力探测下支持问答、入库和学习任务。

**Architecture:** 业务服务只依赖 `EmbeddingProvider` 和 `GenerationProvider` 协议，供应商适配器负责 OpenAI-compatible HTTP 转换。用户密钥采用独立 DEK 的信封加密；所有生成请求经服务端 URL/DNS/连接目标校验和有界上游调用。

**Tech Stack:** Python 3.12、FastAPI、Pydantic 2、SQLAlchemy 2、httpx、cryptography AES-GCM/HKDF、pytest、受控 HTTP 测试服务器。

**Spec:** `docs/superpowers/specs/20-core-features/f11-model-gateway-design.md`、`docs/superpowers/specs/10-platform/f00-shared-contracts-design.md`、`docs/superpowers/specs/10-platform/f04-job-queue-design.md`、`docs/superpowers/specs/20-core-features/f02-f03-auth-courses-design.md`。

## Global Constraints

- Embedding 为部署级 SiliconFlow `BAAI/bge-m3`、1024 维、cosine、L2-normalized；真实响应与模型/维度必须一致。
- 生成模型仅首期 OpenAI-compatible Chat Completions；模型名由用户填写，不在业务代码写死。
- 浏览器不直连供应商；密钥只提交一次、不可回显，不写日志/trace/localStorage/任务 payload/Git。
- 每条凭据随机 256-bit DEK；使用成熟 AEAD、随机 nonce 和绑定配置身份的 AAD，不自写算法。
- 默认拒绝私网、loopback、link-local、组播、保留地址和云元数据；重定向重新完整校验或禁用。
- 参数仅允许 `temperature,max_tokens,top_p`；连接/读取/总超时、响应体、并发、速率和重试均有上限。
- 配置被替换/删除后 Worker 重新加载并验证，旧任务不得继续使用旧凭据。
- 真实模型能力测试只在用户点击或明确批准的运维探测时执行；不包含课程原文，不自动跑评测。
- 无生成配置时，上传、BM25 和已有卡复习不得被阻塞。
- 本计划交付后端 API；完整设置页面在 T11 使用本计划冻结的 OpenAPI 客户端实现。

## Review Focus

- URL 字符串看似公网但 DNS/实际连接变成私网：必须校验所有解析结果与实际 peer，由 Task 2 的 rebinding 测试固定。
- 上游异常或 ORM repr 可能泄漏密钥：错误、日志、任务和 API 输出统一检查，由 Task 1/3 的 secret canary 测试固定。
- 向量返回条数/顺序/模型/维度错误会污染索引：适配器必须在发布前拒绝，由 Task 4 的响应契约测试固定。
- 配置撤销后已排队任务仍可能使用旧密钥：Worker 在执行前重新加载版本和凭据状态，由 Task 5 的竞态测试固定。
- 截断、非 JSON 流帧和 actual_model 不符不能当正常成功：由 Task 4 的流式/响应测试固定。

---

## 文件结构

```text
backend/app/domain/models.py                  # 配置指纹、参数与 profile 选择纯逻辑
backend/app/schemas/models.py                 # 公开 DTO；秘密只存在于创建/替换请求
backend/app/adapters/security/credentials.py  # AEAD 信封加密与解密生命周期
backend/app/adapters/network/egress.py        # URL、DNS、peer、重定向与响应边界
backend/app/adapters/models/{base,openai,siliconflow,errors}.py
backend/app/repositories/model_profiles.py
backend/app/services/models.py
backend/app/api/v1/model_profiles.py
backend/tests/{unit,integration,contract}/test_model_*.py
scripts/probe_embedding.py                   # 显式真实能力探测；无默认调用
```

### Task 1: 密钥信封加密与配置数据边界

**Files:**
- Create: `backend/app/adapters/security/credentials.py`、`backend/app/domain/models.py`
- Create: `backend/app/schemas/models.py`、`backend/app/repositories/model_profiles.py`
- Create: `migrations/versions/0004_model_profiles.py`
- Create: `backend/tests/unit/{test_credential_envelope,test_model_profile_rules}.py`
- Create: `backend/tests/integration/test_model_profile_repository.py`
- Modify: `.env.example`、`pyproject.toml`

**Interfaces:**
- Consumes: F00 Settings、Task 2 DB session/migrations、Task 3 owner context。
- Produces: `CredentialCipher.seal(owner_id: UUID, profile_id: UUID, purpose: str, key_version: int, secret: SecretStr) -> EncryptedCredential`；`CredentialCipher.open(record: EncryptedCredential, identity: CredentialIdentity) -> DecryptedCredential`；`model_profile_fingerprint(profile: ModelProfile) -> str`；`select_learning_profile(profiles: list[ModelProfile]) -> ModelProfile | None`。

- [ ] **Step 1: 写加密和秘密边界的失败测试**

使用测试专用 secret canary，断言 seal 后 DB 字段不含明文；同输入两次密文/nonce 不同；篡改 ciphertext、nonce、AAD、owner/profile/purpose/key_version 均拒绝；列表 DTO/OpenAPI 无 `api_key` 响应；日志、异常、task payload 和 ORM 默认 repr 不含 canary。运行 `.venv/bin/python -m pytest backend/tests/unit/test_credential_envelope.py backend/tests/unit/test_model_profile_rules.py -q` 确认失败。

- [ ] **Step 2: 实现信封加密和配置规则**

采用 AES-256-GCM，随机 32-byte DEK、两个独立随机 12-byte nonce；部署主密钥经 HKDF-SHA256 派生 KEK，info 固定 `zhiyi/model-credential-kek/v1`。AAD 绑定 `owner_id/profile_id/key_version/purpose` 的规范编码。明文 SecretStr 不写入日志或持久任务；主密钥只从环境读取，格式与开发环境生成说明写入无秘密示例。

- [ ] **Step 3: 实现模型表、默认选择和迁移**

`model_profiles` 含 `owner_id,purpose,protocol,base_url,model_name,parameters_json,status,is_default,capabilities_json,last_verified_at,last_error_code,version,deleted_at`；`model_credentials` 按规格独立保存密文。每用户最多一个默认 chat profile 使用部分唯一索引；learning 未配置时选择默认 chat，否则不允许他人配置。profile 更新使用 version 条件更新。

- [ ] **Step 4: 运行聚焦测试并提交**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_credential_envelope.py backend/tests/unit/test_model_profile_rules.py backend/tests/integration/test_model_profile_repository.py -q`，预期全绿；检查迁移 upgrade、密文 AAD 和日志输出。

```bash
git add backend migrations pyproject.toml requirements .env.example
git commit -m "feat: encrypt user model credentials"
```

### Task 2: SSRF 出口安全与有界 HTTP 客户端

**Files:**
- Create: `backend/app/adapters/network/egress.py`
- Create: `backend/tests/unit/{test_egress_url,test_egress_dns}.py`
- Create: `backend/tests/integration/test_egress_transport.py`
- Modify: `pyproject.toml`、`backend/app/core/config.py`

**Interfaces:**
- Consumes: Task 1 Settings 和 profile base URL。
- Produces: `normalize_provider_base_url(raw_url: str, allow_private: bool) -> str`；`resolve_checked_targets(url: str, resolver: Resolver, allow_private: bool) -> list[IPAddress]`；`ProviderHttpClient`（固定 base URL、禁止默认重定向、校验 peer、限制 body/timeout）；`join_chat_completions(base_url: str) -> str`。

- [ ] **Step 1: 写 URL/DNS 攻击样例失败测试**

覆盖非 HTTPS、userinfo、控制字符、异常端口、任意 query、IP 整数/十六进制/IPv4-mapped IPv6、loopback、私网、link-local、组播、保留、未指定地址、元数据地址、DNS 多 A/AAAA 中一个私网、解析后变化、重定向至私网。公网测试域名用注入 resolver，不依赖真实互联网。`ALLOW_PRIVATE_MODEL_ENDPOINTS=true` 只对明确受控测试配置生效。

- [ ] **Step 2: 运行失败测试并实现规范化/解析策略**

运行 `.venv/bin/python -m pytest backend/tests/unit/test_egress_url.py backend/tests/unit/test_egress_dns.py -q` 确认失败。URL join 只取规范化 API 根路径并追加 `/chat/completions`；拒绝所有额外 endpoint 覆盖。解析全部 A/AAAA，只要一个被禁止即拒绝；默认不跟随重定向，避免未经校验的新目标。

- [ ] **Step 3: 写真实连接目标和资源上限失败测试**

用本任务启动的受控临时 HTTP 测试服务与显式私网测试开关模拟端点；伪造 resolver/transport 证明 DNS 校验后 peer 变化仍被拒绝。覆盖连接/读取/总超时、响应体超限、无效 TLS、每用户并发/速率限制。不得通过关闭 TLS 或跳过 peer 校验让测试通过。

- [ ] **Step 4: 实现有界 ProviderHttpClient 并运行测试**

HTTP 客户端固定 DNS 结果/校验实际 peer，TLS 验证保持开启；以流式读取计数限制响应体，不一次性读无限 body。所有网络异常映射为安全错误类型，原始 URL query、Authorization 和上游 body 不透传。运行 `.venv/bin/python -m pytest backend/tests/unit/test_egress_url.py backend/tests/unit/test_egress_dns.py backend/tests/integration/test_egress_transport.py -q`，预期全绿。

- [ ] **Step 5: 提交**

```bash
git add backend pyproject.toml requirements
git commit -m "feat: constrain model provider egress"
```

### Task 3: BYOK 配置 API、连接测试与撤销

**Files:**
- Create: `backend/app/services/models.py`、`backend/app/api/v1/model_profiles.py`
- Create: `backend/tests/contract/test_model_profiles_api.py`
- Create: `backend/tests/integration/{test_model_profile_ownership,test_model_profile_revocation}.py`
- Create: `backend/tests/unit/test_model_provider_selection.py`
- Modify: `backend/app/api/v1/router.py`、`contracts/openapi.json`

**Interfaces:**
- Consumes: Task 1 加密/仓储；Task 2 ProviderHttpClient；F02/F03 会话/CSRF/课程服务。
- Produces: `ModelProfileService.create/replace/delete/get_owned/test_saved/test_unsaved`；`load_active_credential(owner_id: UUID, profile_id: UUID, expected_version: int | None = None) -> ActiveModelCredential`；公开 `ModelProfileResponse`（只有配置状态和不可逆指纹，不含秘密）。

- [ ] **Step 1: 写配置 API 失败测试**

覆盖 GET/POST、GET/PATCH/DELETE `{id}`、未保存/已保存 test 路径；CSRF、归属、额外字段、参数范围、version 冲突、默认配置选择、替换确认和删除。GET/list/OpenAPI/SSE 无 API key；测试连接只发送固定最小 prompt，spy 证明不读取课程原文、不遍历模型列表。错误响应只含稳定错误码。

- [ ] **Step 2: 实现配置服务和路由**

创建时先服务端生成 profile ID 再加密；保存只代表 `UNVERIFIED`，不自动产生外部调用。主动 test 才调用已注入 provider，更新 capabilities/last_verified。替换/删除使用 CSRF、归属、version 和事务；删除软删 profile 并使凭据不可用，历史只保留指纹。他人 profile 在课程设置中拒绝。

- [ ] **Step 3: 写撤销/Worker 竞态失败测试**

模拟任务入队后配置被替换或删除：任务执行前 `load_active_credential` 检查 owner、deleted_at、status、version，拒绝旧版本；已解密但提交前撤销的任务在业务提交事务再次验证配置版本。旧任务 payload 只能含 profile ID/版本/不可逆指纹，不包含 API key。

- [ ] **Step 4: 实现撤销检查并运行验证**

运行 `.venv/bin/python -m pytest backend/tests/contract/test_model_profiles_api.py backend/tests/integration/test_model_profile_ownership.py backend/tests/integration/test_model_profile_revocation.py backend/tests/unit/test_model_provider_selection.py -q`，预期全绿。生成 OpenAPI 并检查无 secret response schema。

- [ ] **Step 5: 提交**

```bash
git add backend contracts
git commit -m "feat: manage private model profiles"
```

### Task 4: Embedding 与生成适配器、模型桩和显式能力探测

**Files:**
- Create: `backend/app/adapters/models/{base,openai,siliconflow,errors,fakes}.py`
- Create: `backend/tests/contract/{test_embedding_adapter,test_generation_adapter,test_model_fakes}.py`
- Create: `scripts/probe_embedding.py`
- Modify: `backend/app/worker/registry.py`、`README.md`、`docs/superpowers/specs/20-core-features/f11-model-gateway-design.md`

**Interfaces:**
- Consumes: Task 1–3 的加密、HTTP 与 profile 加载；F04 Worker 提交接口。
- Produces: `EmbeddingProvider.embed(texts: list[str], *, purpose: str) -> EmbeddingBatch`；`GenerationProvider.generate(request: GenerationRequest, credential: DecryptedCredential) -> GenerationResult`；`GenerationProvider.stream(...) -> AsyncIterator[GenerationEvent]`；统一 `EmbeddingBatch(vectors,actual_model,model_version,dimensions,usage,provider_request_id)`、`GenerationResult(text,structured,actual_model,usage,stop_reason,provider_request_id,latency_ms)` 和 `MODEL_*` 异常。

- [ ] **Step 1: 写 Embedding 响应失败测试**

受控测试桩覆盖 1024 维正常结果、空输入、条数不符、顺序不符、actual_model 不符、1023/1025 维、NaN/Infinity、超限输入、401、429、5xx、超时和截断。仅有效结果 L2 归一化并返回实际 profile；失败不得生成可发布批次。运行红测。

- [ ] **Step 2: 实现 SiliconFlow Embedding 适配器**

部署 URL/密钥来自 Settings，固定模型 `BAAI/bge-m3`；批大小与输入上限先保守配置，真实值经显式探测后调整。严格验证响应条数、顺序、模型、维度和有限浮点；映射为统一异常和有限诊断，不记录文本全文/密钥。

- [ ] **Step 3: 写生成文本/结构化/流式失败测试**

覆盖正常文本、合法结构、非法 JSON、缺字段、额外字段、SSE 分包/多事件同包、`[DONE]`、流中断、stop_reason=length、429/5xx/timeout、actual_model 不符、响应上限和无严格 Schema 能力。截断必须 `OUTPUT_TRUNCATED`，非法结构一次有界重试后降级/失败，不能持续重试扣费。先运行红测。

- [ ] **Step 4: 实现 OpenAI-compatible 适配器和无成本模型桩**

请求仅使用 `temperature,max_tokens,top_p` 白名单；流式按 SSE 帧解析而非网络包；stop_reason/actual_model/usage 进入结果。`fakes.py` 提供可编程、可记录调用的测试 provider，不伪装真实能力。Worker handler 只在固定注册表中接收协议对象，不接收任意 import 路径或密钥。

- [ ] **Step 5: 运行契约测试与可选真实探测**

运行 `.venv/bin/python -m pytest backend/tests/contract/test_embedding_adapter.py backend/tests/contract/test_generation_adapter.py backend/tests/contract/test_model_fakes.py -q`，预期全绿。真实 Embedding 仅在用户明确授权密钥使用、最小文本、次数和预算后运行 `.venv/bin/python scripts/probe_embedding.py`；脚本不读课程资料，不默认执行，输出实际模型/维度/限流诊断且过滤秘密。未授权或未执行时 README 保持 `NOT_RUN`，BYOK 真实能力同样不得由桩推断。

- [ ] **Step 6: 记录真实结果并提交**

如果探测改变批大小/接口行为，先更新 F11 Spec 说明实测依据。README 区分模型桩通过和真实接口 `NOT_RUN`/已验证能力。

```bash
git add backend scripts README.md docs/superpowers/specs/20-core-features/f11-model-gateway-design.md
git commit -m "feat: add bounded model provider adapters"
```
