# Answer badges

Answer badges are selectable text in a normal Markdown reply, used as a short supporting information line rather than a heading or sentence prefix. Proactively use them when a short label makes a category, recommendation, status, version, date, priority, or risk easier to scan; badges can improve an otherwise prose-only answer and can be combined with local HTML when the content needs both.

## Syntax

For versions, dates, statuses, or important notices that benefit from quick scanning, use `**Label text**<!--nb-badge:semantic-->` directly in the normal Markdown answer. Badges are selectable text, not cards, buttons, links, or HTML blocks; do not open a `ui-html` block for them. Use nonempty single-line plain text inside `**`, without nested Markdown, links, or HTML, and place the comment immediately after the closing `**` without spaces.

A badge must be normal Markdown source, not text added inside a `ui-html` fragment. The `.nb-badge` classes used inside HTML fragments are a different presentation mechanism and do not make the `<!--nb-badge:...-->` marker work inside HTML.

## Information-line layout

Ordinary Markdown headings name topics, sections, options, and phases. Badges supplement them with a conclusion, condition, version, status, or risk; they do not replace headings or subheadings. For names such as “适用场景”, “方案 A：本地处理”, or “阶段 1：备份现状”, use a normal heading and let the badge describe what matters about that content.

Usually place the badge information line below the heading and above the prose. Keep consecutive badges on one source line, separated by spaces, so they scan as one group. Leave a Markdown blank line after the entire group before writing the explanatory paragraph; a single newline is not enough to reliably create a separate paragraph. Do not put a blank paragraph after every badge, append the explanation to the final badge, or add a colon, comma, or other punctuation to bridge the group into the prose.

Allow the group to wrap naturally on narrow screens; a shared source line does not require an unbreakable visual row or horizontal scrolling. A block without a heading can also begin with its own badge information line. Choose useful phrases such as “建议直接升级”, “适用于单机部署”, or “删除后不可恢复”, then explain the reasons, conditions, and consequences in the following paragraph. Meaningful punctuation inside a label, such as “重点关注 · v2.3.1”, is fine.

Use this structure actively where it improves reading; there is no fixed usage frequency, required badge count, or requirement to add a heading. It changes generation guidance, not the published syntax, colors, or recognition of historical answers. For a complete reply with recommendations and a version under an ordinary heading, see “Update highlights summary” in [Answer examples](answer-examples.md).

## Semantics and colors

Choose `neutral` (gray) for a category such as “Experimental”; `info` (blue) for additional information such as a release date; `success` (green) for a positive status such as “Latest”; `warning` (orange) for something needing attention; or `danger` (red) for a clear risk or serious consequence. Orange attention and red warning are distinct: keep ordinary notices orange, and use explicit warning text for red badges. Color does not replace the words or an explanation of the consequence.

The five semantics are a closed set:

| Semantic | Color | Use it for |
| --- | --- | --- |
| `neutral` | Gray | A category or classification, such as an experimental option |
| `info` | Blue | Supporting information, such as a version or release date |
| `success` | Green | A positive state, such as a recommended or latest choice |
| `warning` | Orange | Attention that needs review, without implying a severe consequence |
| `danger` | Red | A clear risk, destructive action, or serious consequence |

## Labels and consequences

This example pairs a release status and date with notices and explicit explanations of their consequences:

```markdown
**Latest**<!--nb-badge:success--> **2026 年 12 月 7 日发布**<!--nb-badge:info-->

**重要注意事项**<!--nb-badge:warning-->

编辑并重新发送会改写后续对话。

**警告：不可撤销**<!--nb-badge:danger-->

删除后无法恢复原文件。
```

The first line makes the release status and date scan as one unit. The later labels introduce a consequence before the explanatory sentence, which keeps the color from carrying the meaning by itself.

Use badges for meaningful labels rather than decoration, and keep the explanation in the following paragraph. This generation guidance follows the Skill's channel and enablement settings; disabling the Skill stops the guidance, not recognition of badges already present in an answer. Card badges keep their existing `nb-badge` styles.

## Integrated prose examples

The following illustrative scenarios show badge information lines integrated into complete explanations. Ordinary headings name the topic, option, or phase; badges add a quick condition, recommendation, comparison point, or status, and the prose does the explanatory work. Versions, conditions, and recommendations below are illustrative; in an actual answer, use user-provided or verified information rather than treating these scenarios as facts.

### Ordinary explanation

Reading problem: the reader needs to separate the normal use case from the case that needs extra care.

```markdown
### 适用场景

**适合热点数据、更新不频繁的接口**<!--nb-badge:neutral-->

热点数据明显、更新频率不高的接口，适合先启用缓存。它主要减少重复计算和数据库往返，不会改变第一次请求的耗时。

**个性化很强或频繁变化的数据**<!--nb-badge:warning-->

相比之下，这类数据不宜直接套用同一套过期策略，否则容易读到旧结果。可以先缩短过期时间，再为需要最新结果的请求保留绕过缓存的路径。
```

### Recommendation conclusion

Reading problem: the reader wants a direct recommendation and the reason behind it, not a row of status labels.

```markdown
**推荐先做方案 A**<!--nb-badge:success-->

在这个示例中，流程每月只运行几次，方案 A 的改造范围更小，适合先验证流程。方案 B 的自动化程度更高，但需要补任务队列和失败重试，适合后续使用频率稳定后再投入。

**暂不建议现在迁移**<!--nb-badge:warning-->

当前最大的瓶颈是人工确认，不是执行速度；先把这一步的等待时间降下来，收益更直接。
```

### Option comparison

Reading problem: the two options differ on more than one dimension, and the reader needs to see both the trade-off and the recommendation.

```markdown
### 方案 A：本地处理

**适合小数据量与离线使用**<!--nb-badge:info-->

适合数据量不大、希望离线可用的场景。部署简单，但每次更新规则都要重新发布客户端。

### 方案 B：服务端处理

**适合多端共用规则与集中审计**<!--nb-badge:neutral-->

适合多端共用规则、需要集中审计的场景。统一维护更方便，但会增加服务可用性和网络延迟的考虑。

### 当前建议

**现阶段推荐 A**<!--nb-badge:success-->

如果只有单一客户端且规则不常变化，本地处理的总成本更低。等出现多端同步需求时，再迁移到服务端处理。
```

This related example puts the recommendation and scope beneath ordinary option headings while preserving the local-versus-server trade-off:

```markdown
### 1. 本地处理方案

**推荐优先考虑**<!--nb-badge:success--> **适合单一客户端**<!--nb-badge:neutral-->

规则更新不频繁、数据量不大时，本地处理的部署和维护更简单。后续如果需要多端同步，再考虑把共用规则迁移到服务端。

### 2. 服务端处理方案

**支持多端共用规则**<!--nb-badge:info--> **需要维护服务可用性**<!--nb-badge:warning-->

多个客户端需要统一规则时，集中处理更方便，但需要同时考虑服务可用性和网络延迟。
```

### Phased operation

Reading problem: the reader needs a sequence that can be checked in order, with the risky step called out.

```markdown
### 阶段 1：备份现状

**只读取和复制**<!--nb-badge:neutral-->

先保存现有配置、数据库和启动方式，确认可以在测试环境恢复。这个阶段只读取和复制，不切换线上流量。

### 阶段 2：灰度切换

**先观察少量流量**<!--nb-badge:info-->

先让一小部分流量进入新路径，对比错误率、延迟和日志。观察窗口内没有异常，再逐步扩大比例。

### 阶段 3：清理旧路径

**确认回滚窗口结束**<!--nb-badge:warning-->

确认回滚窗口结束后再删除旧配置。删除前再次核对备份位置和恢复步骤，因为这一步会让回滚变慢。

### 完成标准

**新路径已稳定接管流量**<!--nb-badge:success-->

新路径稳定运行，监控指标正常，并且旧路径已经不再接收流量。
```

### Focus, version, and scope

Reading problem: one section needs a quick view of the focus, version, and applicable deployment before the explanation. The three badges form one information group; the heading still names the mechanism. See the corresponding complete reply in “Quota protection with a grouped information line” in [Answer examples](answer-examples.md).

```markdown
### 4. 额度保护机制

**重点关注**<!--nb-badge:warning--> **v2.3.1**<!--nb-badge:info--> **适用于多实例共享额度**<!--nb-badge:neutral-->

多个实例共享同一份额度时，需要统一检查可用额度，并明确查询失败时的处理方式。这一节重点关注额度检查与请求放行之间的关系。
```

### Risk information without a heading

Reading problem: a short operation notice needs a clear consequence and a next step, but no extra heading. The danger label states the risk, the warning label gives the check, and the following paragraph explains both.

```markdown
**删除后不可恢复**<!--nb-badge:danger--> **先核对备份**<!--nb-badge:warning-->

确认备份可用后再删除旧文件。删除前检查备份位置和恢复步骤，避免失去需要保留的原始内容。
```
