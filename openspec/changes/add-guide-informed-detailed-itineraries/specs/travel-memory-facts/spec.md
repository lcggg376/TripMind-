## MODIFIED Requirements

### Requirement: Explicit, inferred and sensitive memories have different activation rules
系统 SHALL 自动激活用户明确表达的普通旅行事实，MUST 把推断事实以及过敏、医疗饮食和无障碍事实保存为待确认候选，并 MUST 丢弃禁止保存的个人信息。用户个人陈述与粘贴的攻略原文混排在一条消息中时，整条消息只供本次使用，自动和归档提取均须排除该消息作为长期记忆的依据。

#### Scenario: Explicit ordinary preference
- **WHEN** 用户明确表示通常喜欢博物馆
- **THEN** 系统创建 active 全局事实并记录证据消息

#### Scenario: Protected accessibility fact
- **WHEN** 用户明确描述行动能力限制
- **THEN** 系统创建 candidate 且在用户批准前不得注入新会话

#### Scenario: Prohibited personal information
- **WHEN** 对话包含证件号、联系方式、精确住址或支付信息
- **THEN** 系统不得把该内容保存为 memory fact

#### Scenario: 混合消息和个人偏好分条发送
- **WHEN** 一条消息含用户个人陈述和攻略原文，用户另发“记住，我平时喜欢吃清淡的”
- **THEN** 单独的偏好消息可作为长期记忆证据，混合消息的序号不能作为长期事实或待确认候选的证据。

### Requirement: Corrections and forgetting preserve audit history
系统 SHALL 通过 supersede 或软删除处理明确纠正和遗忘，不得把相互矛盾的 active 事实简单并列追加。含用户陈述与攻略原文的混合消息 MUST 整条排除在长期记忆纠正和遗忘操作之外。

#### Scenario: User corrects a preference
- **WHEN** 用户明确用新偏好替代已有 active 事实
- **THEN** 旧事实变为 superseded，新事实变为 active，用户 memory revision 递增

#### Scenario: User asks to forget
- **WHEN** 用户明确要求忘记匹配事实
- **THEN** 匹配事实立即软删除且不再进入任何新快照

#### Scenario: 归档含有矛盾说法的混合消息
- **WHEN** 用户已有长期偏好，一条包含用户陈述与攻略引文的消息出现了相反说法，随后归档对话
- **THEN** 原事实及其状态保留。该条消息不能触发新增、替换或遗忘操作。
