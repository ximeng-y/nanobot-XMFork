import { useRef } from "react";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SidebarSelectionHighlight } from "@/components/SidebarSelectionHighlight";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function Harness({ activeId, targetByRef }: { activeId: string | null; targetByRef: boolean }) {
  const target = useRef<HTMLButtonElement>(null);
  return <SidebarSelectionHighlight activeId={activeId} scope="test" data-testid="highlight-container"
    targetRef={targetByRef ? target : undefined}
    targetSelector={targetByRef ? undefined : "[aria-current=page]"}>
    <button ref={activeId === "first" ? target : undefined} aria-current={activeId === "first" ? "page" : undefined}>First</button>
    <button ref={activeId === "second" ? target : undefined} aria-current={activeId === "second" ? "page" : undefined}>Second</button>
  </SidebarSelectionHighlight>;
}

function ScrollHarness() {
  const target = useRef<HTMLButtonElement>(null);
  return <SidebarSelectionHighlight activeId="inside" scope="scroll" data-testid="highlight-container" targetRef={target}>
    <div data-testid="scroll-box" style={{ overflowY: "auto" }}>
      <button ref={target} aria-current="page">Inside</button>
    </div>
  </SidebarSelectionHighlight>;
}

function boxRect(top: number, height: number): DOMRect {
  return {
    x: 0,
    y: top,
    width: 240,
    height,
    top,
    right: 240,
    bottom: top + height,
    left: 0,
    toJSON: () => ({}),
  };
}

describe("sidebar selection highlight geometry", () => {
  it.each([true, false])("updates the animated width as its target resizes (target by ref: %s)", (targetByRef) => {
    let width = 272.25;
    let frameId = 0;
    const frames = new Map<number, FrameRequestCallback>();
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
      frames.set(++frameId, callback);
      return frameId;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation((id) => {
      frames.delete(id);
    });
    const paint = () => act(() => {
      const callbacks = [...frames.values()];
      frames.clear();
      callbacks.forEach((callback) => callback(performance.now()));
    });
    const resizes: Array<() => void> = [];
    vi.stubGlobal("ResizeObserver", class {
      constructor(callback: () => void) { resizes.push(callback); }
      observe() {}
      disconnect() {}
    });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const container = this.dataset.testid === "highlight-container";
      const second = this.textContent === "Second";
      const inset = container ? 0 : second ? 24 : 8;
      const x = 100.5 + inset;
      const y = container ? 20.5 : second ? 100.5 : 60.5;
      const w = container ? width : width - inset - 8;
      return { x, y, left: x, top: y, right: x + w, bottom: y + 32, width: w, height: 32, toJSON() {} };
    });
    const { rerender } = render(<Harness activeId="first" targetByRef={targetByRef} />);
    const highlight = screen.getByTestId("test-selection-highlight");
    expect(highlight).toHaveStyle({ left: "0px", top: "0px", width: "256.25px", height: "32px", transform: "translate3d(8px, 40px, 0)" });
    paint();

    // After initial placement, every observer update changes the animation's
    // destination rather than waiting for a pointer-up or resize-end event.
    rerender(<Harness activeId="first" targetByRef={targetByRef} />);
    width = 300;
    act(() => resizes.at(-1)?.());
    width = 420;
    act(() => resizes.at(-1)?.());
    expect(frames.size).toBe(1);
    expect(highlight).toHaveStyle({ width: "256.25px" });
    paint();
    expect(highlight).toHaveStyle({ width: "404px" });
    expect(highlight.style.transitionProperty).not.toBe("none");
    width = 320;
    act(() => resizes.at(-1)?.());
    paint();
    expect(highlight).toHaveStyle({ width: "304px" });
    expect(highlight.style.transitionProperty).not.toBe("none");
    rerender(<Harness activeId="second" targetByRef={targetByRef} />);
    paint();
    expect(highlight).toHaveStyle({ width: "288px", transform: "translate3d(24px, 80px, 0)" });
    expect(highlight.style.transitionProperty).not.toBe("none");
    act(() => resizes.at(-1)?.());
    expect(frames.size).toBe(1);
    rerender(<Harness activeId={null} targetByRef={targetByRef} />);
    expect(frames.size).toBe(0);
    expect(highlight).toHaveStyle({ opacity: "0" });
  });

  it("clips the highlight to a nested scroll area that moves the target out of view", () => {
    let frameId = 0;
    const frames = new Map<number, FrameRequestCallback>();
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
      frames.set(++frameId, callback);
      return frameId;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation((id) => {
      frames.delete(id);
    });
    const paint = () => act(() => {
      const callbacks = [...frames.values()];
      frames.clear();
      callbacks.forEach((callback) => callback(performance.now()));
    });
    let targetTop = 120;
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      if (this.dataset.testid === "highlight-container") return boxRect(0, 400);
      if (this.dataset.testid === "scroll-box") return boxRect(100, 60);
      return boxRect(targetTop, 32);
    });
    render(<ScrollHarness />);
    const box = screen.getByTestId("scroll-box");
    Object.defineProperty(box, "scrollHeight", { value: 500, configurable: true });
    Object.defineProperty(box, "clientHeight", { value: 60, configurable: true });
    const highlight = screen.getByTestId("scroll-selection-highlight");
    expect(highlight.style.clipPath).toBe("");
    paint();

    targetTop = 60;
    act(() => { box.dispatchEvent(new Event("scroll")); });
    paint();
    expect(highlight.style.clipPath).toBe("inset(40px 0 0px 0)");
    // The highlight lands on the scrolled row in the same frame instead of
    // animating from its previous position inside the viewport.
    expect(highlight.style.transform).toBe("translate3d(0px, 60px, 0)");
    expect(highlight.style.transitionProperty).toBe("none");
    paint();
    expect(highlight.style.transitionProperty).toBe("");

    targetTop = 120;
    act(() => { box.dispatchEvent(new Event("scroll")); });
    paint();
    expect(highlight.style.clipPath).toBe("");
  });
});
