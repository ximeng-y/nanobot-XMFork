import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

describe("MarkdownText lazy renderer failure", () => {
  it("keeps rendering plain text if the markdown renderer chunk fails to load", async () => {
    vi.resetModules();
    vi.doMock("@/components/MarkdownTextRenderer", () => {
      throw new Error("markdown renderer failed to load");
    });
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

    try {
      const { MarkdownText } = await import("@/components/MarkdownText");

      render(<MarkdownText>hello **markdown**</MarkdownText>);

      await waitFor(() => {
        expect(screen.getByText("hello **markdown**")).toBeInTheDocument();
      });
    } finally {
      consoleError.mockRestore();
      vi.doUnmock("@/components/MarkdownTextRenderer");
    }
  });

  it("projects answer badges independently when the renderer chunk fails, including streaming updates", async () => {
    vi.resetModules();
    vi.doMock("@/components/MarkdownTextRenderer", () => {
      throw new Error("markdown renderer failed to load");
    });
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const example = "`**example**<!--nb-badge:danger-->`";

    try {
      const { MarkdownText } = await import("@/components/MarkdownText");
      const { container, rerender } = render(
        <MarkdownText answerBadges streaming>{example + "\n**Latest**<!--nb-badge:suc"}</MarkdownText>,
      );
      await waitFor(() => expect(container.textContent).toBe(example + "\n**Latest**"));

      rerender(<MarkdownText answerBadges streaming>{example + "\n**Latest**<!--nb-badge:success-->"}</MarkdownText>);
      await waitFor(() => expect(container.textContent).toBe(example + "\n**Latest**"));

      rerender(<MarkdownText answerBadges>{example + "\n**警告**<!--nb-badge:danger-->"}</MarkdownText>);
      await waitFor(() => expect(container.textContent).toBe(example + "\n**警告**"));
    } finally {
      consoleError.mockRestore();
      vi.doUnmock("@/components/MarkdownTextRenderer");
    }
  });

  it("preserves escaped source and updates when both markdown loaders fail", async () => {
    vi.resetModules();
    vi.doMock("@/components/MarkdownTextRenderer", () => {
      throw new Error("markdown vendor failed to load");
    });
    vi.doMock("@/components/AnswerBadgeTextFallback", () => {
      throw new Error("markdown vendor failed to load");
    });
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const source = '<img src=x onerror="alert(1)">\n**Latest**<!--nb-badge:success-->';

    try {
      const { MarkdownText } = await import("@/components/MarkdownText");
      const { container, rerender } = render(
        <MarkdownText answerBadges>{source}</MarkdownText>,
      );
      await waitFor(() => expect(container.textContent).toBe(source));
      expect(container.querySelector("img")).toBeNull();

      const streamingSource = source + "\n**警告**<!--nb-badge:dan";
      rerender(<MarkdownText answerBadges streaming>{streamingSource}</MarkdownText>);
      await waitFor(() => expect(container.textContent).toBe(streamingSource));

      const completedSource = streamingSource + "ger-->";
      rerender(<MarkdownText answerBadges>{completedSource}</MarkdownText>);
      await waitFor(() => expect(container.textContent).toBe(completedSource));
    } finally {
      consoleError.mockRestore();
      vi.doUnmock("@/components/MarkdownTextRenderer");
      vi.doUnmock("@/components/AnswerBadgeTextFallback");
    }
  });
});
