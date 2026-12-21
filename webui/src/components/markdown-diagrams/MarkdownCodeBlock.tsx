import { Component, lazy, Suspense, useContext, type ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { CodeBlock } from "@/components/CodeBlock";
import { MarkdownCodeContext } from "./context";
import { InteractiveUiMessageContext } from "@/components/markdown-ui/context";
import { findUiHtmlBlocks } from "@/components/markdown-ui/static-check";

const MermaidBlock = lazy(() => import("./MermaidBlock"));
const InteractiveHtmlBlock = lazy(() => import("@/components/markdown-ui/InteractiveHtmlBlock"));

class DiagramBoundary extends Component<{ children: ReactNode; fallback: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? this.props.fallback : this.props.children; }
}

export function MarkdownCodeBlock({ code, language, blockIndex = -1 }: { code: string; language?: string; blockIndex?: number }) {
  const { t } = useTranslation();
  const { streaming, highlight } = useContext(MarkdownCodeContext);
  const message = useContext(InteractiveUiMessageContext);
  const source = <CodeBlock language={language || "text"} code={code} className="my-3" highlight={highlight} showLineNumbers={code.includes("\n")} />;
  if (language?.toLowerCase() === "ui-html") {
    const globalIndex = blockIndex < 0 ? -1 : blockIndex + (message?.blockOffset ?? 0);
    const block = message ? findUiHtmlBlocks(message.rawContent)[globalIndex] : undefined;
    const html = block?.html ?? code;
    const preparing = <div className="my-3 rounded-lg border border-border px-3 py-2 text-xs text-muted-foreground" role="status" aria-busy="true">
      {streaming ? t("interactiveUi.generatingLines", { lines: html ? html.split("\n").length : 0 }) : t("interactiveUi.generating")}
    </div>;
    if (streaming && !block?.closed) return preparing;
    return <DiagramBoundary fallback={<details className="my-3 text-xs text-muted-foreground"><summary>{t("interactiveUi.errors.render")}</summary>{source}</details>}>
      <Suspense fallback={preparing}><InteractiveHtmlBlock source={html} blockIndex={globalIndex} /></Suspense>
    </DiagramBoundary>;
  }
  if (language?.toLowerCase() !== "mermaid") return source;
  const preparing = <div aria-busy={streaming}>{source}</div>;
  if (streaming) return preparing;
  return <DiagramBoundary key={code} fallback={<><p className="text-xs text-muted-foreground" role="status">{t("diagram.errors.load")}</p>{source}</>}>
    <Suspense fallback={preparing}><MermaidBlock source={code} /></Suspense>
  </DiagramBoundary>;
}
