# F11 Embedding 与用户 BYOK 模型接入技术方案

- 状态：已实现并通过受控响应/模型桩测试（2026-12-25，`feature/f11-model-gateway` 功能分支待 PR 合并）；真实模型调用与能力探测 `NOT_RUN`；2026-12-25 明确 Embedding 由部署方启动时配置校验，结构化降级只适用于可选组件
- 日期：2026-12-23
- 前置：F00/F02/F04
- 责任：模型接入负责人

## 1. 范围与决策

部署级 Embedding 使用 SiliconFlow `BAAI/bge-m3`、1024 维；生成模型由用户在设置页配置 OpenAI-compatible Chat Completions 接口。后端代理全部模型调用，浏览器不直连模型供应商。

Embedding 是部署方在启动前配置并校验的运行前提，用户只需配置自己的对话模型；首版不把“无 Embedding”作为常规运行分支。

不内置虚构供应商、模型价格或上下文限制；具体 API 行为以用户/部署配置和真实响应校验为准。不自动用他人密钥或平台生成模型兜底。

## 2. 数据模型

### `model_profiles`

```text
id UUID PK, owner_id UUID NULL, purpose VARCHAR(32),
display_name VARCHAR(100), protocol VARCHAR(48),
base_url TEXT, model_name VARCHAR(200),
parameters_json JSONB, status VARCHAR(24),
is_default BOOLEAN DEFAULT FALSE,
capabilities_json JSONB, last_verified_at TIMESTAMPTZ NULL,
last_error_code VARCHAR(80) NULL, version INTEGER NOT NULL DEFAULT 1,
created_at, updated_at, deleted_at
```

Embedding profile 为部署级只读投影，不暴露部署密钥。生成 profile 必须 owner_id=当前用户；`purpose ∈ chat/learning`。每用户最多一个默认 chat profile，learning 可空并回退到默认 chat。

### `model_credentials`

```text
id UUID PK, profile_id UUID UNIQUE,
wrapped_dek BYTEA, encrypted_secret BYTEA,
wrap_nonce BYTEA, secret_nonce BYTEA,
key_version INTEGER, created_at, rotated_at
```

凭据与 profile 分离，默认查询不加载密文。数据库不保存 DEK、主密钥或明文 API Key。删除 profile 软删除配置并清除可用凭据；历史追踪只保留不可逆配置指纹。

## 3. 密钥信封加密

1. 部署主密钥从 `MODEL_CREDENTIAL_MASTER_KEY` 读取，使用成熟 AEAD/KDF 库，不自写加密算法。
2. 每条新凭据生成随机 256-bit DEK；用主密钥派生的 KEK 加密封装 DEK，用 DEK 加密用户 API Key。
3. 每次加密使用独立随机 nonce；AAD 绑定 `owner_id/profile_id/key_version/purpose`，防止密文跨配置替换。
4. 密钥只在请求/Worker 调用生命周期内解密；解密对象不写日志、任务 payload、ORM 普通响应或异常。
5. 轮换主密钥需离线重封装流程与失败恢复；主密钥丢失后用户重新填写，不能恢复。
6. API 列表只返回 `credential_configured: true` 和安全掩码（例如末四位可选），不提供原密钥查询。

具体算法、KDF 和密钥格式在 F00 依赖审核中锁定，测试包含密文篡改、跨 profile AAD、nonce 唯一性和错误日志脱敏。

## 4. 模型适配器

```python
class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str], *, purpose: str) -> EmbeddingBatch: ...

class GenerationProvider(Protocol):
    async def generate(self, request: GenerationRequest,
                       credential: DecryptedCredential) -> GenerationResult: ...
    async def stream(self, request: GenerationRequest,
                     credential: DecryptedCredential) -> AsyncIterator[GenerationEvent]: ...
```

EmbeddingBatch：`vectors, actual_model, model_version?, dimensions, usage, provider_request_id`。GenerationResult：`text/structured, actual_model, usage, stop_reason, provider_request_id, latency_ms`。统一异常：`MODEL_AUTH_FAILED, MODEL_RATE_LIMITED, MODEL_TIMEOUT, MODEL_UNAVAILABLE, MODEL_INVALID_RESPONSE, MODEL_CONTEXT_TOO_LONG, MODEL_UNSUPPORTED_CAPABILITY`。

Embedding 请求使用部署配置的固定 base URL 和密钥，批大小/输入长度经真实 API 验证；响应必须验证条数、顺序、模型、1024 维和有限数值。任何 profile 改变需要新索引。

生成 profile 的 `base_url` 指兼容 API 根路径，adapter 用固定 URL join 规则拼接 `/chat/completions`，不允许请求覆盖完整 endpoint。参数白名单：`temperature, max_tokens, top_p`，有范围和总 token 上限；不转发任意上游参数。

## 5. BYOK 配置 API 与页面

以下路径均带 `/api/v1` 前缀。

| 路径 | 行为 |
| --- | --- |
| `GET /model-profiles` | 本人配置列表，不含密钥 |
| `POST /model-profiles` | 创建并加密保存；默认状态未验证 |
| `GET/PATCH/DELETE /model-profiles/{id}` | 查看非秘密信息/替换/删除；带 version |
| `POST /model-profiles/test` | 主动测试未保存配置，不读取课程原文 |
| `POST /model-profiles/{id}/test` | 测试已保存配置；更新 capabilities/last_verified |

请求示例：

```json
{
  "display_name": "我的模型",
  "purpose": "chat",
  "protocol": "openai_chat_completions",
  "base_url": "https://provider.example/v1",
  "api_key": "once-only-secret",
  "model_name": "user-supplied-model",
  "parameters": {"temperature": 0.2, "max_tokens": 2048}
}
```

测试连接发送固定最小 prompt，不包含课程资料，不遍历模型列表或自动跑评测。保存配置不等于验证成功；前端显示“未验证/验证中/可用/失败”和已验证的文本/流式/结构化能力。删除/替换需要 CSRF 和确认，立即影响新任务。

## 6. SSRF 与出口安全

1. 仅允许 HTTPS（显式开发环境白名单可允许受控 HTTP）；拒绝 userinfo、非默认异常端口、控制字符、IP 混淆表示和任意 URL query。
2. URL 规范化后解析全部 A/AAAA，阻止 loopback、私网、link-local、组播、保留、未指定地址和云元数据地址。
3. 连接时固定/验证实际 IP，处理 DNS rebinding；禁止自动跟随重定向，或每次重新完整校验。
4. 设置连接/读取/总超时、响应体上限、TLS 校验、每用户并发/速率与有界重试。
5. `ALLOW_PRIVATE_MODEL_ENDPOINTS=true` 只用于明确受信私有部署，不公网多租户开启；Docker 访问宿主机需专门网络配置。
6. 上游错误只映射安全错误码和简短信息，不透传 Authorization、完整 URL、密钥或完整响应。

## 7. 失败与业务行为

- 无生成 profile：上传、BM25、已有卡片复习可用；问答/生成制卡/模型记忆提炼提示 `GENERATION_PROFILE_REQUIRED`。
- 配置被删除/替换：Worker 执行前重新验证 profile 所有权、状态和版本，旧任务不能使用撤销凭据。
- 限流/超时：使用 F04 有界退避，不无限扣费；长问答达到总时限明确失败。
- 无严格 Schema 能力：可选结构化组件（UI 块、卡片、记忆提炼等）使用受约束 prompt + JSON parse + Schema 校验 + 一次重试；失败只丢弃该组件或走其明确降级，不伪装支持。课程问答正文按 F08 使用纯文本流式与检索编号映射，不依赖结构化 JSON，也不能降级为未校验的普通课程回答。
- 模型响应的 actual model 与配置不符：记录配置错误，不纳入正常评测结果。

## 8. 验收

1. 密钥只写不回显，密文/AAD/nonce/轮换测试通过，日志和错误无秘密。
2. SSRF 覆盖 IPv4/IPv6、DNS 变化、重定向、userinfo、私网/元数据和私网开关。
3. 模型桩覆盖流式、非法 JSON、超时、429、5xx、截断、actual_model 不符。
4. Embedding 1024 维、条数/顺序/模型/非法数值校验正确。
5. 删除/撤销 profile 后 Worker 不能继续调用；默认 chat/learning 选择规则正确。
6. 真实接口能力只在用户明确触发时验证，未调用前标 `NOT_RUN`。

## 9. T04 实现与验证记录（2026-12-25）

- 迁移 `0004_model_profiles` 新增 `model_profiles`、`model_credentials`、默认 chat 部分唯一索引与 `courses (generation_profile_id, owner_id)` 复合外键；软删除 profile 时清除可用凭据，配置指纹由非秘密配置按规范化 JSON 计算。
- 凭据信封加密使用 `cryptography` 51.0.1 的 AES-256-GCM 与 HKDF-SHA256：`MODEL_CREDENTIAL_MASTER_KEY` 派生 KEK，每次封装生成随机 256-bit DEK 与独立 96-bit nonce，AAD 绑定 owner/profile/purpose/key_version；密钥字段使用 `SecretStr`，解密对象与密文 repr 脱敏，不进入 API 响应、日志或任务 payload。
- 出口安全实现 URL 规范化、私网/元数据/混淆 IP 拒绝、DNS 全量校验与固定已校验 IP 连接，连接实际 peer 不一致即拒绝；禁止重定向，限制响应体/流大小、连接/读取/总超时、TLS 校验与每用户并发/速率；`ALLOW_PRIVATE_MODEL_ENDPOINTS=true` 时才开放受控私网 HTTP/端口。请求不携带 `Authorization`、完整 URL 或密钥到错误。
- BYOK API 实现配置列表/创建/查看/替换/删除与未保存/已保存连接测试；保存为 `UNVERIFIED`，替换/删除需要 CSRF、归属、版本和确认，变更配置会重置验证状态；测试连接只发送固定最小 prompt，不读取课程原文或遍历模型列表，错误只映射稳定错误码。删除或替换后 `load_active_credential` 与事务内 `verify_active_profile` 重新检查 owner、deleted_at、`AVAILABLE` 状态与版本，旧版本任务无法继续使用撤销凭据。
- 适配器实现 SiliconFlow `BAAI/bge-m3` Embedding（保守批大小 16、单输入 4096 字符，严格校验条数/顺序/模型/1024 维/有限浮点并做 L2 归一化）与 OpenAI-compatible 生成（参数白名单、结构化 JSON 解析/Schema 校验与一次有界重试、SSE 帧解析、`OUTPUT_TRUNCATED` 截断错误）。`fakes.py` 提供可记录、可编程且不伪装真实能力的测试桩；固定注册表 `ModelProtocolRegistry` 只接受显式协议对象，不接受字符串/import 路径或密钥。
- `scripts/probe_embedding.py` 默认输出 `NOT_RUN` 不执行真实调用；仅在用户明确授权密钥使用、次数和预算后以 `--execute` 运行，不读取课程资料，输出过滤后的实际模型/维度/用量或稳定错误码。探测只声明文本连接成功，不推断流式或结构化能力。
- 已验证（2026-12-25）：受控响应/模型桩契约测试与 PostgreSQL 集成测试通过，全量 `ZHIYI_INTEGRATION=1 .venv/Scripts/python.exe -m pytest -q` 为 `369 passed`；`scripts/check_contracts.py` 通过并通过契约测试固定响应无密钥；`scripts/probe_embedding.py` 默认执行输出 `NOT_RUN`。真实 SiliconFlow/OpenAI-compatible 接口调用、真实流式/结构化能力、预算消耗和完整前端页面仍为 `NOT_RUN`。
