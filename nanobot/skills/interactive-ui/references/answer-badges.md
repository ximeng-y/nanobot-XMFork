# Answer badges

Answer badges are selectable inline text in a normal Markdown reply. Use them when a short label makes a category, status, version, date, priority, or risk easier to scan; badges can improve an otherwise prose-only answer and can be combined with local HTML when the content needs both.

## Syntax

For versions, dates, statuses, or important notices that benefit from quick scanning, use `**Label text**<!--nb-badge:semantic-->` directly in the normal Markdown answer. Badges are selectable inline text, not cards, buttons, links, or HTML blocks. They can sit within a sentence, next to each other, or in a separate paragraph; do not open a `ui-html` block for them. Use nonempty single-line plain text inside `**`, without nested Markdown, links, or HTML, and place the comment immediately after the closing `**` without spaces.

A badge must be normal Markdown source, not text added inside a `ui-html` fragment. The `.nb-badge` classes used inside HTML fragments are a different presentation mechanism and do not make the `<!--nb-badge:...-->` marker work inside HTML.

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

Use badges for meaningful labels rather than decoration, and keep the explanation beside them. This generation guidance follows the Skill's channel and enablement settings; disabling the Skill stops the guidance, not recognition of badges already present in an answer. Card badges keep their existing `nb-badge` styles.

## Integrated prose examples

The following illustrative scenarios show badges carrying information inside complete prose. The surrounding sentences do the explanatory work; the badge supplies a quick category, recommendation, comparison point, or stage marker. In an actual answer, use user-provided or verified conditions rather than treating these scenarios as facts.

### Ordinary explanation

Reading problem: the reader needs to separate the normal use case from the case that needs extra care.

```markdown
**适用场景**<!--nb-badge:neutral-->

热点数据明显、更新频率不高的接口，适合先启用缓存。它主要减少重复计算和数据库往返，不会改变第一次请求的耗时。

相比之下，**个性化很强或频繁变化的数据**<!--nb-badge:warning--> 不宜直接套用同一套过期策略，否则容易读到旧结果。可以先缩短过期时间，再为需要最新结果的请求保留绕过缓存的路径。
```

### Recommendation conclusion

Reading problem: the reader wants a direct recommendation and the reason behind it, not a row of status labels.

```markdown
**推荐先做方案 A**<!--nb-badge:success-->

在这个示例中，流程每月只运行几次，方案 A 的改造范围更小，适合先验证流程。方案 B 的自动化程度更高，但需要补任务队列和失败重试，适合后续使用频率稳定后再投入。

**暂不建议现在迁移**<!--nb-badge:warning-->：当前最大的瓶颈是人工确认，不是执行速度；先把这一步的等待时间降下来，收益更直接。
```

### Option comparison

Reading problem: the two options differ on more than one dimension, and the reader needs to see both the trade-off and the recommendation.

```markdown
**方案 A：本地处理**<!--nb-badge:info--> 适合数据量不大、希望离线可用的场景。部署简单，但每次更新规则都要重新发布客户端。

**方案 B：服务端处理**<!--nb-badge:neutral--> 适合多端共用规则、需要集中审计的场景。统一维护更方便，但会增加服务可用性和网络延迟的考虑。

**现阶段推荐 A**<!--nb-badge:success-->：如果只有单一客户端且规则不常变化，本地处理的总成本更低。等出现多端同步需求时，再迁移到服务端处理。
```

### Phased operation

Reading problem: the reader needs a sequence that can be checked in order, with the risky step called out.

```markdown
**阶段 1：备份现状**<!--nb-badge:neutral-->

先保存现有配置、数据库和启动方式，确认可以在测试环境恢复。这个阶段只读取和复制，不切换线上流量。

**阶段 2：灰度切换**<!--nb-badge:info-->

先让一小部分流量进入新路径，对比错误率、延迟和日志。观察窗口内没有异常，再逐步扩大比例。

**阶段 3：清理旧路径**<!--nb-badge:warning-->

确认回滚窗口结束后再删除旧配置。删除前再次核对备份位置和恢复步骤，因为这一步会让回滚变慢。

**完成标准**<!--nb-badge:success-->：新路径稳定运行，监控指标正常，并且旧路径已经不再接收流量。
```
