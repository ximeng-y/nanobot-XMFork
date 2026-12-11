import { afterEach, expect, test } from "bun:test"
import { createTestRenderer, type TestRendererSetup } from "@opentui/core/testing"
import { mount } from "../app/test-support"
import { extractInteractiveCardTitle } from "./transcript"

let setup: TestRendererSetup | undefined
afterEach(() => { if (setup && !setup.renderer.isDestroyed) setup.renderer.destroy(); setup = undefined })

test("ui-html renders a short placeholder without exposing HTML source", async () => {
  setup = await createTestRenderer({ width: 100, height: 25 })
  const app = mount(setup)
  app.accept({ event: "stream_end", chat_id: "chat", text: "Before\n```ui-html\n<!-- title: Comparison -->\n<section><p>PRIVATE SOURCE</p></section>\n```\nAfter" })
  await setup.flush()
  const frame = setup.captureCharFrame()
  expect(frame).toContain("Interactive card: Comparison")
  expect(frame).toContain("view in WebUI")
  expect(frame).toContain("Before")
  expect(frame).toContain("After")
  expect(frame).not.toContain("PRIVATE SOURCE")
})

test("extracts a title or leaves untitled cards generic", () => {
  expect(extractInteractiveCardTitle('<!-- title: Compare -->\n<div>content</div>')).toBe("Compare")
  expect(extractInteractiveCardTitle('<div data-nb-title="Metrics">content</div>')).toBe("Metrics")
  expect(extractInteractiveCardTitle("<p>untitled</p>")).toBeNull()
})
