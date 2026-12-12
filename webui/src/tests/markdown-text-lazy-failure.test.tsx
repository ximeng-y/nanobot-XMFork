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
});
