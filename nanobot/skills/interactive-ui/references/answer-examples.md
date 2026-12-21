# Answer examples

This reference shows how a complete WebUI answer can combine normal prose, answer badges, and one or more local HTML fragments. Each section starts from a reading problem or a representative user request, then shows how the visual and explanatory parts work together; the examples are expandable patterns rather than fixed templates.

Use the numbers, versions, dates, activity details, and URLs below as clearly labeled sample data, not as real product facts or guaranteed image sources. In an actual answer, replace them with user-provided or verified information. Keep answer badges in normal Markdown as supporting information lines, usually below ordinary headings, with consecutive badges separated by spaces on one source line and a blank line before the prose. Use only the HTML capabilities described in the HTML contract, including supported links and images; do not move Markdown badge markers into HTML.

## Data presentation and comparison

Reading problem: the reader needs the overall trend first, then a compact view of where the values diverge.

示例请求：用户提供了近四周的接口性能数据，想知道哪一周最值得排查。以下数字均为示例数据。

**异常集中在第 3 周**<!--nb-badge:warning-->

第 4 周已经回落，但还没有恢复到第 2 周的水平，所以排查重点应先放在第 3 周的发布记录、流量和数据库指标上。

```ui-html
<!-- title: Four-week response time sample -->
<section aria-labelledby="perf-caption">
  <h3 id="perf-caption">示例数据：近四周 P95 响应时间</h3>
  <div class="nb-stack">
    <div class="nb-grid">
      <div class="nb-stat"><span class="nb-stat-label">第 1 周</span><span class="nb-stat-value">420 ms</span></div>
      <div class="nb-stat"><span class="nb-stat-label">第 2 周</span><span class="nb-stat-value">380 ms</span></div>
      <div class="nb-stat"><span class="nb-stat-label">第 3 周</span><span class="nb-stat-value">610 ms</span></div>
      <div class="nb-stat"><span class="nb-stat-label">第 4 周</span><span class="nb-stat-value">450 ms</span></div>
    </div>
    <div class="nb-stack" style="gap:8px" aria-label="P95 响应时间对比">
      <div><div class="nb-row" style="justify-content:space-between"><span>第 1 周</span><span class="nb-muted">420 ms</span></div><div class="nb-bar"><div class="nb-bar-fill" style="--v:69%"></div></div></div>
      <div><div class="nb-row" style="justify-content:space-between"><span>第 2 周</span><span class="nb-muted">380 ms</span></div><div class="nb-bar"><div class="nb-bar-fill" style="--v:62%"></div></div></div>
      <div><div class="nb-row" style="justify-content:space-between"><span>第 3 周</span><span class="nb-muted">610 ms</span></div><div class="nb-bar"><div class="nb-bar-fill" style="--v:100%"></div></div></div>
      <div><div class="nb-row" style="justify-content:space-between"><span>第 4 周</span><span class="nb-muted">450 ms</span></div><div class="nb-bar"><div class="nb-bar-fill" style="--v:74%"></div></div></div>
    </div>
  </div>
</section>
```

第 3 周相比第 2 周上升了约 61%，但单看响应时间还不能确定根因。下一步应把同期的慢查询数、数据库连接等待时间和发布记录放在一起对照，再判断是查询退化、流量变化，还是两者叠加。

## Long answer readability

Reading problem: a multi-stage answer needs a readable sequence, detail without one oversized card, and a separate checklist for routine work and rollback.

示例请求：把一个每天运行的 Python 脚本从 Windows 迁到 Ubuntu 服务器，按阶段说明，并给出上线前和回滚检查。以下环境与文件名为示例。

**目标是先保证可回滚，再逐步自动化**<!--nb-badge:info-->

现有脚本 `sync_report.py` 读取 `C:\reports`，每天把汇总文件写到共享目录；迁移时保留原来的输出约定，先把运行入口换掉，再处理定时和监控。

```ui-html
<!-- title: Migration phases -->
<ol class="nb-steps" aria-label="迁移阶段">
  <li class="nb-step">
    <strong>准备运行环境</strong>
    <p class="nb-muted">复制代码、安装依赖、准备输出目录。</p>
  </li>
  <li class="nb-step">
    <strong>切换调度入口</strong>
    <p class="nb-muted">先用手动触发验证，再交给计划任务。</p>
  </li>
  <li class="nb-step">
    <strong>观察与收尾</strong>
    <p class="nb-muted">核对日志和产物，确认回滚窗口结束。</p>
  </li>
</ol>
```

迁移不能只把脚本文件复制过去。第一阶段要在服务器上建立独立的虚拟环境，并确认 Python 版本、系统时区、输出目录权限和中文字体等依赖与本地一致；第二阶段先手动执行一次完整任务，检查生成的文件名、编码和汇总数字，再把同一命令交给 `systemd` 定时器或其他现有调度器。

```ui-html
<!-- title: Migration checklists -->
<div class="nb-tabs" aria-label="迁移检查清单">
  <button class="nb-tab" type="button" aria-selected="true" aria-controls="preflight-panel" data-nb-tab="preflight-panel">上线前</button>
  <button class="nb-tab" type="button" aria-selected="false" aria-controls="rollback-panel" data-nb-tab="rollback-panel">回滚</button>
  <div class="nb-panel" id="preflight-panel" data-nb-panel="preflight-panel">
    <p><strong>上线前确认</strong></p>
    <ul>
      <li>手动运行产物与旧环境逐项一致。</li>
      <li>日志包含开始时间、耗时和失败原因。</li>
      <li>输出目录可写，磁盘余量足够。</li>
      <li>连续两次定时触发均成功。</li>
    </ul>
  </div>
  <div class="nb-panel" id="rollback-panel" data-nb-panel="rollback-panel" hidden>
    <p><strong>回滚步骤</strong></p>
    <ol>
      <li>停用服务器上的定时任务。</li>
      <li>恢复 Windows 任务计划并手动触发一次。</li>
      <li>对照数据库中最近一次成功时间，确认没有重复写入。</li>
    </ol>
  </div>
</div>
```

上线前检查确认的是新路径能否独立完成工作，回滚检查确认的是旧路径仍然可用。

**旧任务计划先不要删除**<!--nb-badge:warning-->

至少保留一个完整运行周期，确认服务器产物、日志和告警都正常后，再移除旧配置。

## Theory and concept explanation

Reading problem: the reader needs to understand the responsibilities and information flow between retrieval and generation, not just two definitions.

示例请求：解释检索增强生成中“检索”和“生成”各自负责什么。下图为示例流程。

检索增强生成，就是先找与问题相关的资料，再让模型结合这些资料回答。检索解决“依据从哪里来”，生成解决“怎样把依据组织成回答”；下面用带引用校验的示例流程说明它们如何配合。

```ui-html
<!-- title: Retrieval augmented generation flow -->
<figure>
  <figcaption id="rag-caption">示例流程：一次检索增强生成</figcaption>
  <svg viewBox="0 0 720 230" role="img" aria-labelledby="rag-caption rag-title rag-desc" style="width:100%;height:auto">
    <title id="rag-title">问题经过检索、上下文组装和生成，最后得到带依据的回答</title>
    <desc id="rag-desc">五个节点依次连接，引用校验会回看检索结果。</desc>
    <defs>
      <marker id="rag-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
        <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--nb-muted)" />
      </marker>
    </defs>
    <g fill="var(--nb-surface)" stroke="var(--nb-border)">
      <rect x="15" y="76" width="112" height="68" rx="10" />
      <rect x="157" y="76" width="124" height="68" rx="10" />
      <rect x="311" y="76" width="124" height="68" rx="10" />
      <rect x="465" y="76" width="112" height="68" rx="10" />
      <rect x="607" y="76" width="98" height="68" rx="10" />
    </g>
    <g fill="var(--nb-fg)" font-size="14" text-anchor="middle">
      <text x="71" y="106">用户问题</text>
      <text x="79" y="124" fill="var(--nb-muted)" font-size="11">目标与约束</text>
      <text x="219" y="106">检索</text>
      <text x="219" y="124" fill="var(--nb-muted)" font-size="11">查找相关材料</text>
      <text x="373" y="106">上下文组装</text>
      <text x="373" y="124" fill="var(--nb-muted)" font-size="11">筛选并排序</text>
      <text x="521" y="106">生成</text>
      <text x="521" y="124" fill="var(--nb-muted)" font-size="11">组织回答</text>
      <text x="656" y="106">引用校验</text>
      <text x="656" y="124" fill="var(--nb-muted)" font-size="11">核对依据</text>
    </g>
    <g stroke="var(--nb-muted)" stroke-width="1.5" marker-end="url(#rag-arrow)">
      <line x1="127" y1="110" x2="151" y2="110" />
      <line x1="281" y1="110" x2="305" y2="110" />
      <line x1="435" y1="110" x2="459" y2="110" />
      <line x1="577" y1="110" x2="601" y2="110" />
    </g>
    <path d="M 656 144 C 656 194 219 194 219 150" fill="none" stroke="var(--nb-accent)" stroke-width="1.5" stroke-dasharray="5 4" marker-end="url(#rag-arrow)" />
    <text x="438" y="211" fill="var(--nb-muted)" font-size="12" text-anchor="middle">发现依据不足或相互矛盾时，补充检索</text>
  </svg>
</figure>
```

检索负责找到可能相关的材料，并保留来源；上下文组装负责把问题、候选材料和必要约束整理成可用的输入；生成负责组织语言和结论；引用校验则检查回答是否真的得到这些材料支持。

**检索结果不是答案本身**<!--nb-badge:info-->

如果检索到的材料过时、互相矛盾，或者与问题只有表面相关，生成阶段也不会自动修正来源问题。因此，回答里需要区分“材料明确支持的内容”和“根据材料作出的推断”。

## Update highlights summary

Reading problem: the reader wants to know what changed, whether to upgrade, and which configuration detail needs attention before acting.

示例请求：总结 v2.4.0 更新对现有部署的影响。以下版本号、日期和性能数字均为示例数据。

### 一、更新概览

**示例更新 v2.4.0**<!--nb-badge:info--> **建议评估后升级**<!--nb-badge:success-->

本次主要影响导出性能、失败任务恢复和一项配置键名，部署方式没有变化。

### 二、主要变化

```ui-html
<!-- title: Example release highlights -->
<section aria-labelledby="release-caption">
  <h3 id="release-caption">示例数据：v2.4.0 关键变化</h3>
  <div class="nb-grid">
    <div class="nb-card">
      <p><span class="nb-badge nb-badge-accent">性能</span></p>
      <p>批量导出速度约为旧版的 1.8 倍。</p>
    </div>
    <div class="nb-card">
      <p><span class="nb-badge">可靠性</span></p>
      <p>失败任务可从上次检查点继续。</p>
    </div>
    <div class="nb-card">
      <p><span class="nb-badge">配置</span></p>
      <p>旧键名仍可读取，但会产生弃用提示。</p>
    </div>
  </div>
</section>
```

导出速度和失败恢复属于直接收益，适合在升级后优先验证。配置键名变化不会立即阻止启动，但如果准备长期维护，应在发布窗口内把旧键名替换为新键名，并从备份中保留一份旧配置用于回滚。

### 三、上线前检查

**上线前先确认自定义配置**<!--nb-badge:warning-->

示例中的兼容读取只是一层过渡，真正需要检查的是当前部署是否覆盖了默认配置、启动参数是否引用旧键名，以及回滚包能否读取新配置。三项都确认后，再安排升级。

### 四、我的升级建议

**建议升级至 v2.4.0**<!--nb-badge:success--> **优先检查配置兼容性**<!--nb-badge:warning-->

本次升级的主要收益是导出性能和失败任务恢复。升级前先检查配置键名是否变化，并保留当前版本的配置备份；确认兼容后，再切换到新版本。

## Recommendation in a prose-only answer

Reading problem: the user wants a practical recommendation in a small-team scenario, and badges can make the decision and its boundary easier to scan without adding HTML.

示例场景：一个 6 人团队要做内部知识库，当前主要是文档检索和少量后台写入。下面是示例回答。

**推荐先选 SQLite**<!--nb-badge:success-->

只要服务部署在单台机器上、写入量不大，SQLite 就足够支撑内部知识库，部署和备份也更简单。把数据库文件放在持久化目录，并定期做一致性备份即可。

**出现多实例或持续并发写入时改选 PostgreSQL**<!--nb-badge:warning-->

这时继续用 SQLite 会引入跨进程写锁、共享存储和故障切换问题，维护成本反而更高。判断点不是团队人数，而是是否真的需要多个实例同时写入。

### 迁移条件

**需求明确后再迁移**<!--nb-badge:info-->

先保持数据访问层简单，不把 SQLite 特有语法散落到业务代码里。等并发写入或多实例部署成为明确需求，再迁移到 PostgreSQL，通常比一开始就承担额外运维更合适。

## Quota protection with a grouped information line

Reading problem: a mechanism explanation needs its focus, version, and deployment scope at a glance without turning each badge into a heading. The section below is part of a complete prose-only reply; the version and conditions are illustrative.

示例请求：说明多个实例共享额度时，额度保护机制需要注意什么。以下版本和部署条件均为示例。

共享额度时，关键是让各个实例按同一套规则判断请求能否放行。下面单独说明额度保护这一节；实际处理方式应以当前部署的约定为准。

### 4. 额度保护机制

**重点关注**<!--nb-badge:warning--> **v2.3.1**<!--nb-badge:info--> **适用于多实例共享额度**<!--nb-badge:neutral-->

多个实例共享同一份额度时，需要统一检查可用额度，并明确查询失败时的处理方式。这一节重点关注额度检查与请求放行之间的关系。

梳理时先确认额度由谁维护、各实例在什么位置检查，以及查询失败时按什么规则处理，再核对请求放行是否遵循这些约定。

## Cover-style visual composition

Reading problem: the user needs a compact activity cover that combines a local visual, a clear title, and essential event information.

示例请求：为一场城市夜跑活动制作信息封面。以下活动名、日期和地点均为示例数据。

示例活动定于 12 月 20 日 19:30 在滨江广场开跑，全程 5 公里；先用一张紧凑封面汇总核心信息。

```ui-html
<!-- title: Example city night run cover -->
<figure>
  <svg viewBox="0 0 720 360" role="img" aria-labelledby="night-run-title night-run-desc" style="width:100%;height:auto;border-radius:14px;display:block">
    <title id="night-run-title">示例城市夜跑活动封面</title>
    <desc id="night-run-desc">主题色渐变夜空、城市轮廓、跑步路线和活动时间地点。</desc>
    <defs>
      <linearGradient id="night-sky" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="var(--nb-surface-alt)" />
        <stop offset="0.58" stop-color="var(--nb-surface)" />
        <stop offset="1" stop-color="var(--nb-bg)" />
      </linearGradient>
      <linearGradient id="night-route" x1="0" y1="0" x2="1" y2="0">
        <stop offset="0" stop-color="var(--nb-accent)" />
        <stop offset="1" stop-color="var(--nb-link)" />
      </linearGradient>
    </defs>
    <rect width="720" height="360" rx="14" fill="url(#night-sky)" />
    <circle cx="591" cy="82" r="42" fill="var(--nb-accent)" opacity="0.18" />
    <circle cx="591" cy="82" r="24" fill="var(--nb-accent)" opacity="0.55" />
    <path d="M 0 274 L 72 248 L 118 260 L 170 222 L 226 250 L 286 214 L 348 254 L 412 224 L 480 252 L 548 226 L 616 248 L 720 216 L 720 360 L 0 360 Z" fill="var(--nb-fg)" opacity="0.08" />
    <path d="M 66 293 C 174 231 238 327 342 264 S 530 216 655 281" fill="none" stroke="url(#night-route)" stroke-width="9" stroke-linecap="round" />
    <circle cx="66" cy="293" r="10" fill="var(--nb-accent)" />
    <circle cx="655" cy="281" r="10" fill="var(--nb-link)" />
    <text x="48" y="78" fill="var(--nb-accent)" font-size="15" font-weight="700" letter-spacing="3">NIGHT RUN · SAMPLE</text>
    <text x="48" y="132" fill="var(--nb-fg)" font-size="42" font-weight="750">城市夜跑</text>
    <text x="50" y="165" fill="var(--nb-muted)" font-size="18">沿着江风跑完 5 公里</text>
    <g fill="var(--nb-fg)" font-size="16">
      <text x="50" y="218">12 月 20 日 19:30</text>
      <text x="50" y="244">起点：滨江广场</text>
    </g>
    <rect x="48" y="314" width="153" height="30" rx="15" fill="var(--nb-accent)" />
    <text x="124" y="334" fill="var(--nb-accent-fg)" font-size="14" font-weight="700" text-anchor="middle">示例活动信息</text>
  </svg>
  <figcaption>封面突出活动名、时间、地点和路线意象，详细说明继续放在正常正文中。</figcaption>
</figure>
```

封面适合用于活动介绍的开场，突出活动名、时间、地点和主题；路线细节、装备建议等信息继续在正文中展开。

**报名信息需核实**<!--nb-badge:warning-->

报名链接可以放在 HTML 的原生 `<a>` 中，也可以放在正常 Markdown 正文里；用户点击后由宿主在新标签页打开。实际回答使用用户提供或已核实的链接，并说明报名截止时间和名额规则。

## Remote image cover with source links

Reading problem: the user has an event page and a cover image, and needs a readable activity introduction with a text source link and a clickable image. Keep prose before and after the fragment, provide meaningful `alt` text and reserved image space, and let the host handle link opening and local image failure.

示例请求：根据活动页面和封面图片，介绍一场城市夜跑活动。以下活动名、时间、地点、报名规则和 `example.com` 地址均为演示内容，图片地址不保证能加载；实际回答应替换为用户提供或已核实的信息。

### 城市夜跑活动

**示例活动**<!--nb-badge:neutral--> **报名规则需核实**<!--nb-badge:warning-->

这场示例活动计划于 12 月 20 日 19:30 从滨江广场出发，沿江完成 5 公里夜跑。下面把封面与来源放在一起，点击封面或文字链接都可以查看活动页面；图片暂时无法加载时，活动说明和来源链接仍可阅读。

```ui-html
<!-- title: Example linked city night run cover -->
<figure>
  <a href="https://example.com/events/city-night-run" style="display:block">
    <img src="https://example.com/images/city-night-run-cover.jpg" alt="示例城市夜跑封面：滨江夜景与 5 公里跑步路线，点击查看活动页面" width="720" height="360" style="width:100%;height:auto;aspect-ratio:2 / 1;object-fit:cover;display:block;border-radius:14px">
  </a>
  <figcaption style="display:grid;gap:6px">
    <strong style="color:var(--nb-fg)">城市夜跑 · 示例活动</strong>
    <span>12 月 20 日 19:30 · 滨江广场出发 · 全程 5 公里</span>
    <a href="https://example.com/events/city-night-run">查看活动来源与报名说明（示例链接）</a>
  </figcaption>
</figure>
```

示例报名截止时间为 12 月 18 日 18:00，名额为 100 人，报满即止。参加前应查看活动页中的路线、装备建议和天气安排；真实活动的报名截止时间与名额规则以已核实的来源为准。封面只补充视觉信息，不能替代这些正文说明。

## Coordinate plot for option trade-offs

Reading problem: two options trade off along different dimensions, and the reader needs to see the overall shape before reading the recommendation.

When two options trade off along different dimensions, a small coordinate plot communicates the difference faster than a table:

```ui-html
<!-- title: Option trade-offs -->
<figure>
  <figcaption id="tradeoff-caption">Delivery trade-offs</figcaption>
  <svg viewBox="0 0 560 190" role="img" aria-labelledby="tradeoff-caption tradeoff-title" style="width:100%;height:auto">
    <title id="tradeoff-title">Option A favors speed, while Option B favors flexibility</title>
    <line x1="55" y1="155" x2="520" y2="155" stroke="var(--nb-border)" />
    <line x1="55" y1="155" x2="55" y2="20" stroke="var(--nb-border)" />
    <text x="55" y="180" fill="var(--nb-muted)" font-size="12">High flexibility →</text>
    <text x="7" y="24" fill="var(--nb-muted)" font-size="12">High speed ↑</text>
    <circle cx="150" cy="62" r="9" fill="var(--nb-accent)" />
    <text x="168" y="67" fill="var(--nb-fg)" font-size="14">Option A</text>
    <circle cx="420" cy="118" r="9" fill="var(--nb-link)" />
    <text x="438" y="123" fill="var(--nb-fg)" font-size="14">Option B</text>
  </svg>
</figure>
```

Choose A when delivery speed is the constraint; choose B when requirements are likely to keep changing.

## Side-by-side option comparison

Reading problem: the reader needs to compare two candidate plans across the same key attributes quickly, without a wide table or dense paragraphs.

示例请求：对比托管云服务与本地自建两种部署方案的关键指标。以下上线周期、费用和运维描述均为示例数据。

**先按运维人力决定部署方式**<!--nb-badge:info-->

如果团队没有专职运维且希望尽快上线，优先选托管云服务；只有在数据必须留在内网或需要深度定制时，再考虑本地自建。

```ui-html
<!-- title: Side-by-side deployment comparison -->
<div class="nb-split" aria-label="部署方案对比（示例数据）">
  <div class="nb-card">
    <h3>托管云服务 <span class="nb-badge nb-badge-accent">上手快</span></h3>
    <div class="nb-kv">
      <div class="nb-kv-row"><span class="nb-kv-key">首期上线</span><span class="nb-kv-val">约 1 天</span></div>
      <div class="nb-kv-row"><span class="nb-kv-key">示例月费</span><span class="nb-kv-val">¥680 起</span></div>
      <div class="nb-kv-row"><span class="nb-kv-key">运维负担</span><span class="nb-kv-val">低（自动备份与升级）</span></div>
      <div class="nb-kv-row"><span class="nb-kv-key">数据位置</span><span class="nb-kv-val">云厂商托管区域</span></div>
    </div>
  </div>
  <div class="nb-card">
    <h3>本地自建 <span class="nb-badge">可控性强</span></h3>
    <div class="nb-kv">
      <div class="nb-kv-row"><span class="nb-kv-key">首期上线</span><span class="nb-kv-val">约 1–2 周</span></div>
      <div class="nb-kv-row"><span class="nb-kv-key">示例月费</span><span class="nb-kv-val">硬件折旧 + 运维工时</span></div>
      <div class="nb-kv-row"><span class="nb-kv-key">运维负担</span><span class="nb-kv-val">中高（自行监控与容灾）</span></div>
      <div class="nb-kv-row"><span class="nb-kv-key">数据位置</span><span class="nb-kv-val">完全留在内网</span></div>
    </div>
  </div>
</div>
```

前期验证阶段用托管云能更快跑通业务，待合规边界和持续调用量明确后，再评估是否把核心组件迁回内网。

## Revision diff and script-free checklist filtering

Reading problem: the reader wants to review wording changes at a glance and filter a short checklist by category locally without writing any custom script.

示例请求：润色一条发布说明，并把上线前检查项整理成可按类别筛选的清单。以下文案与检查项均为示例数据。

润色后的版本去掉了含糊表述，明确了维护窗口与影响范围；下方清单使用宿主内置筛选属性，点击类别标签即可本地过滤并自动保留当前选中态。

```ui-html
<!-- title: Revision diff and filterable checklist -->
<div class="nb-stack">
  <div class="nb-diff" aria-label="示例文案修订对比">
    <p><strong>发布说明修订（示例）</strong></p>
    <p>系统将于今晚进行升级，<del class="nb-diff-del">期间可能会有点不稳定</del><ins class="nb-diff-add">23:00–23:15 导出接口将暂停约 15 分钟</ins>，其余查询功能不受影响。</p>
  </div>
  <div class="nb-stack" data-nb-filter-group="release-check" aria-label="可筛选检查项（示例）">
    <div class="nb-row" role="group" aria-label="按类别筛选">
      <button class="nb-chip" type="button" data-nb-filter="all" aria-pressed="true">全部</button>
      <button class="nb-chip" type="button" data-nb-filter="config" aria-pressed="false">配置</button>
      <button class="nb-chip" type="button" data-nb-filter="verify" aria-pressed="false">验证</button>
    </div>
    <div class="nb-card" data-nb-filter-item="config">
      <p><span class="nb-badge">配置</span></p>
      <p>备份当前环境变量与旧版配置文件。</p>
    </div>
    <div class="nb-card" data-nb-filter-item="verify">
      <p><span class="nb-badge nb-badge-accent">验证</span></p>
      <p>维护窗口结束后执行一次导出冒烟测试。</p>
    </div>
    <div class="nb-card" data-nb-filter-item="config verify">
      <p><span class="nb-badge">配置 · 验证</span></p>
      <p>确认告警通知群已收到维护开始与恢复消息。</p>
    </div>
  </div>
</div>
```

修订对比把“受影响的功能”和“持续时长”说清楚，便于值班和业务方同步预期；同时涉及多类别的检查项可以在 `data-nb-filter-item` 中以空格分隔多个标签，无需手写筛选脚本。
