import { useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { MessageBubble, MessageCopyButton } from "@/components/MessageBubble";
import { ThreadComposer } from "@/components/thread/ThreadComposer";
import { InteractiveUiActionsContext } from "@/components/markdown-ui/context";
import { findUiHtmlBlocks, replaceUiHtmlBlock } from "@/components/markdown-ui/static-check";
import type { InteractiveUiActions } from "@/components/markdown-ui/types";
import { initializeI18n } from "@/i18n";
import "../src/globals.css";

const card = `<!-- title: Compare options -->
<div class="nb-stack">
<div class="nb-grid"><div class="nb-card nb-stat"><span class="nb-stat-label">Steps</span><strong class="nb-stat-value">3</strong></div><div class="nb-card"><h3>Local interaction</h3><p>No network requests</p></div></div>
<div class="nb-tabs"><button class="nb-tab" data-nb-tab="a" aria-selected="true">Tab A</button><button class="nb-tab" data-nb-tab="b">Tab B</button><section data-nb-panel="a">First panel</section><section data-nb-panel="b" hidden>Second panel</section></div>
<div class="nb-row"><button data-nb-fill="Option A">Fill A</button><button data-nb-fill="Option B">Fill B</button><button id="ordinary">Ordinary action</button></div>
<label class="nb-field">Hours <input id="hours" type="range" min="1" max="8" value="2"></label>
<button class="nb-btn-primary" data-nb-submit="" id="confirm">Confirm estimate</button>
</div>
<script>
document.querySelector('#ordinary').onclick = () => window.nanobot.submit('MUST NOT SEND');
document.querySelector('#hours').oninput = () => { window.nanobot.saveState({hours:document.querySelector('#hours').value}); window.nanobot.submit('MUST NOT SEND'); };
const saved = window.nanobot.loadState(); if(saved) document.querySelector('#hours').value = saved.hours;
document.querySelector('#confirm').onclick = () => window.nanobot.submit('Estimate: '+document.querySelector('#hours').value+' hours');
</script>`;
const fenced = (html: string) => `\`\`\`ui-html\n${html}\n\`\`\``;
const mode = new URLSearchParams(location.search).get("mode") ?? "normal";

function Fixture() {
  const initial = mode === "runtime" ? card + "<script>throw new Error('Broken card')</script>"
    : mode === "syntax" ? card + "<script>const broken = ;</script>"
    : mode === "empty" || mode === "exhausted" ? ""
    : mode === "oversize" ? `<div>${"x".repeat(262144)}</div>` : card;
  const [content, setContent] = useState(() => localStorage.getItem("fixture:repaired:" + mode) ?? "Before\n" + fenced(initial) + "\nAfter");
  const [repairs, setRepairs] = useState(0);
  const [sent, setSent] = useState<string[]>([]);
  const [fill, setFill] = useState<{ id: number; sourceKey: string; text: string } | null>(null);
  const [clear, setClear] = useState<{ id: number; sourceKey: string } | null>(null);
  const signal = useRef(0);
  const readonly = mode === "readonly";
  const actions = useMemo<InteractiveUiActions>(() => ({
    chatId: "fixture", storageScope: "fixture-host", canRepair: !readonly, readonly,
    fillComposer: (sourceKey, text) => setFill({ id: ++signal.current, sourceKey, text }),
    submitFromCard: (sourceKey, text) => { setSent((rows) => [...rows, text]); setClear({ id: ++signal.current, sourceKey }); },
    repairCard: async (request) => {
      setRepairs((value) => value + 1);
      await new Promise((resolve) => setTimeout(resolve, 100));
      if (mode === "exhausted") return {
        html: null, content: null, persisted: true, attempts_used: request.mode === "auto" ? 3 : 1,
        static_issues: [], model_name: "fixture-model", failure_reason: "Fixture repair failed.",
      };
      const next = replaceUiHtmlBlock(content, request.block_index, card);
      setContent(next);
      localStorage.setItem("fixture:repaired:" + mode, next);
      return { html: card, content: next, persisted: true, attempts_used: 1, static_issues: [], model_name: "fixture-model" };
    },
  }), [content, readonly]);
  const message = { id: "assistant", role: "assistant" as const, content, nodeId: "node", turnId: "turn", createdAt: 1, readonly };
  return <main style={{ maxWidth: 760, margin: "32px auto", padding: 20 }}>
    <button onClick={() => document.documentElement.classList.toggle("dark")}>Toggle theme</button>
    <output aria-label="Repair requests">{repairs}</output>
    <output aria-label="Sent messages">{JSON.stringify(sent)}</output>
    <InteractiveUiActionsContext.Provider value={actions}><MessageBubble message={message} /><MessageCopyButton message={message} /></InteractiveUiActionsContext.Provider>
    <ThreadComposer onSend={(text) => { setSent((rows) => [...rows, text]); return true; }}
      cardFillRequest={fill} clearCardFillSignal={clear} draftKey="fixture" disabled={readonly} />
    <span aria-label="Card count">{findUiHtmlBlocks(content).length}</span>
  </main>;
}

await initializeI18n();
createRoot(document.getElementById("root")!).render(<Fixture />);
