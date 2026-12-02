import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";

import { ReasoningRow } from "@/components/thread/activity/ReasoningRow";

it("keeps the compact preview bounded without exposing hidden reasoning in a tooltip", async () => {
  const user = userEvent.setup();
  const text = 'The user is saying "hi" again. I should respond in Chinese, concisely and in a friendly manner.';
  const { container } = render(<ReasoningRow text={text} streaming={false} />);
  const line = screen.getByTestId("activity-line");

  expect(container.querySelector("[title]")).toBeNull();
  await user.hover(line);
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  await user.unhover(line);
  await user.tab();
  expect(line).toHaveFocus();
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
});

it("bounds the preview and reveals the current text as a multiline body on demand", async () => {
  const user = userEvent.setup();
  const text = "A long reasoning paragraph. ".repeat(2_000) + "\noriginal tail";
  const { container, rerender } = render(<ReasoningRow text={text} streaming collapsible />);
  const disclosure = screen.getByRole("button", { name: text.slice(0, 512) + "…" });

  expect(disclosure).toHaveAttribute("data-thread-disclosure", "");
  expect(disclosure).toHaveAttribute("aria-expanded", "false");
  expect(disclosure.textContent).toBe(text.slice(0, 512) + "…");
  expect(container.querySelector("[data-sheen-text]")).toBeNull();
  expect(container.querySelector("[title]")).toBeNull();
  expect(screen.getByTestId("activity-reasoning-marker")).toHaveAttribute("data-state", "thinking");
  expect(screen.queryByTestId("reasoning-body")).not.toBeInTheDocument();
  expect(screen.queryByText(text)).not.toBeInTheDocument();
  await user.hover(disclosure);
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  await user.unhover(disclosure);

  const bodyId = disclosure.getAttribute("aria-controls");
  expect(bodyId).toBeTruthy();
  await user.click(disclosure);
  expect(disclosure).toHaveAttribute("aria-expanded", "true");
  const body = screen.getByTestId("reasoning-body");
  expect(document.getElementById(bodyId!)).toBe(body);
  expect(body.textContent).toBe(text);
  expect(body).toHaveClass("whitespace-pre-wrap", "break-words");
  expect(disclosure).toBeInTheDocument();
  expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

  rerender(<ReasoningRow text={text + " latest tail"} streaming collapsible />);
  expect(disclosure).toHaveAttribute("aria-expanded", "true");
  expect(body.textContent).toBe(text + " latest tail");

  await user.click(disclosure);
  expect(disclosure).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByTestId("reasoning-body")).not.toBeInTheDocument();
});

it("keeps the existing text animation for short active reasoning", () => {
  const { container } = render(<ReasoningRow text="Short active reasoning" streaming />);
  expect(container.querySelector("[data-sheen-text]")).toHaveAttribute("data-sheen-text", "Short active reasoning");
});

it("does not split a surrogate pair at the reasoning preview boundary", () => {
  render(<ReasoningRow text={"x".repeat(511) + "🚀 tail"} streaming />);
  expect(screen.getByTestId("activity-line").textContent).toBe("x".repeat(511) + "…");
});
