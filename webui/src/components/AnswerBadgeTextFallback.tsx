import { projectAnswerBadgeText } from "@/lib/answer-badge-markdown";

/** 纯文本降级按需加载，与主渲染器分开，避免提前加载 Markdown 解析器。 */
export default function AnswerBadgeTextFallback({ source, streaming }: { source: string; streaming: boolean }) {
  return projectAnswerBadgeText(source, streaming);
}
