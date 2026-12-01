# LLM 提供商配置

本项目支持多个 LLM 提供商，通过环境变量 `LLM_PROVIDER` 灵活切换。

## 支持的提供商

### 1. DeepSeek（默认）

高性能、低成本的国产大模型。

**配置步骤：**

```bash
# 在 .env.local 中配置
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=your_deepseek_key
# DEEPSEEK_MODEL=deepseek-v4-flash  # 可选，默认值已设置
# DEEPSEEK_BASE_URL=https://api.deepseek.com  # 可选：兼容服务地址
# DEEPSEEK_HTTP_PROXY=http://127.0.0.1:7890  # 可选：仅 DeepSeek 请求走代理
# MAIN_AGENT_MODEL=deepseek-v4-pro            # 可选：主 Agent，默认继承 DEEPSEEK_MODEL
# MAIN_AGENT_REASONING_EFFORT=high            # high 或 max
# PLANNING_AGENT_MODEL=deepseek-v4-pro        # 可选：规划 Agent，默认继承 DEEPSEEK_MODEL
# PLANNING_AGENT_REASONING_EFFORT=high        # high 或 max
```

**可用模型：**
- `deepseek-v4-flash`（默认，快速）
- `deepseek-v4-pro`（更强大）

主 Agent 和规划 Agent 固定使用 DeepSeek thinking 模式。其他辅助任务仍按
`LLM_PROVIDER` 和各自模型变量运行，不会无条件开启 thinking。thinking 模式不发送
`temperature`，默认推理强度为 `high`，可分别调整为 `max`。

**API 获取：**
https://platform.deepseek.com

---

### 2. 豆包（Doubao）

字节跳动出品的大模型，通过 Volces Ark 平台提供。

**配置步骤：**

```bash
# 在 .env.local 中配置
LLM_PROVIDER=doubao
DOUBAO_API_KEY=xxxxxxxxxxxxxxxx
# DOUBAO_MODEL=doubao-pro-4k  # 可选，默认值已设置
```

**可用模型：**
- `doubao-pro-4k`（默认）
- `doubao-vision-pro-4k`（支持视觉）

**API 获取：**
https://console.volcengine.com/ark

在火山方舟获取 API 密钥。需要指定推理端点时，将端点 ID 填入 `DOUBAO_MODEL`。
```bash
DOUBAO_API_KEY=your_ark_api_key
DOUBAO_MODEL=your_model_or_endpoint_id
```

---

## 工作原理

所有 LLM 调用通过统一的工厂函数完成：

- `app/llm/factory.py` — 工厂函数（自动选择提供商）
- `app/llm/deepseek.py` — DeepSeek 客户端实现
- `app/llm/doubao.py` — 豆包客户端实现

核心函数：
- `build_chat_llm()` — 创建聊天客户端
- `build_structured_llm()` — 创建结构化输出客户端

默认主 Agent 与规划 Agent 使用 DeepSeek。使用统一工厂的辅助任务可通过 `LLM_PROVIDER` 切换提供商。

---

## 切换提供商

**方法 1：环境变量**
```bash
export LLM_PROVIDER=doubao
python run.py
```

**方法 2：.env.local 配置**
```
LLM_PROVIDER=doubao
DOUBAO_API_KEY=your_api_key
```

**方法 3：容器部署**
```bash
docker run -e LLM_PROVIDER=doubao -e DOUBAO_API_KEY=xxx my_app
```

---

## 故障排查

### 1. 提供商不支持

```
ValueError: 未知的 LLM 提供商：xxx，支持：deepseek, doubao
```

**解决：** 检查 `LLM_PROVIDER` 环境变量，确保值为 `deepseek` 或 `doubao`。

### 2. API Key 缺失

```
RuntimeError: 缺少 DOUBAO_API_KEY。请在 .env.local 中配置后重试。
```

**解决：** 
- 确认 API Key 已在 `.env.local` 中配置
- 重启应用以加载新的环境变量
- 检查 Key 格式是否正确（无多余空格）

### 3. 连接失败

如果遇到网络问题，可检查：
- VPN/代理配置（可设置 `DEEPSEEK_HTTP_PROXY`，或通用的 `HTTPS_PROXY` 环境变量）
- API 端点是否可访问
- 防火墙配置

---

## 开发指南

### 添加新的 LLM 提供商

1. **创建提供商模块** `app/llm/newprovider.py`：
   ```python
   def build_chat_newprovider(*, model: str | None = None, temperature: float = 0) -> Any:
       # 实现 ChatOpenAI 兼容的客户端
       ...

   def build_structured_newprovider(schema: type[SchemaT], ...) -> Any:
       # 实现结构化输出
       ...
   ```

2. **更新工厂函数** `app/llm/factory.py`：
   ```python
   def resolve_llm_provider() -> LLMProvider:
       # 在类型注解中添加新提供商
       # 在验证逻辑中添加支持
       ...

   def build_structured_llm(...):
       if provider == "newprovider":
           from app.llm.newprovider import build_structured_newprovider
           return build_structured_newprovider(...)
   ```

3. **更新文档** 本文件，记录新提供商的配置方式

---

## 使用建议

- **开发环境**：使用成本低的模型（如 `deepseek-v4-flash`）
- **生产环境**：根据成本和质量需求，在 DeepSeek 和豆包间选择
- **A/B 测试**：使用工厂函数易于在两个提供商间快速切换
