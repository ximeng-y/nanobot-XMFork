import { expect, test } from "@playwright/test";

for (const theme of ["light", "dark"] as const) {
  for (const width of [1280, 390]) {
    test(`cross-session bubbles keep their source and layout at ${width}px in ${theme}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript((dark) => document.documentElement.classList.toggle("dark", dark), theme === "dark");
      await page.goto("/browser/fixture.html?case=session-messages");
      const incoming = page.locator("[data-session-message]");
      await expect(incoming).toHaveCount(2);
      await expect(incoming.first().getByText("@mira", { exact: true })).toBeVisible();
      await expect(incoming.first().getByText("Looks good.", { exact: true })).toBeVisible();
      await expect(incoming.last().locator("strong")).toHaveText("Review notes");
      await expect(incoming.last().locator("li")).toHaveCount(2);
      await expect(incoming.last().getByRole("link", { name: "Release notes" })).toHaveAttribute("href", "https://example.com/release-notes");
      const code = incoming.last().locator("pre");
      await expect(code).toBeVisible();

      const layout = await page.getByRole("main", { name: "Session messages" }).evaluate((main) => {
        const rows = [...main.querySelectorAll<HTMLElement>("[data-session-message]")];
        const own = main.querySelector<HTMLElement>("[data-user-text-bubble] > p")!;
        const ownStyle = getComputedStyle(own);
        const ownRect = own.getBoundingClientRect();
        const threadRow = own.closest<HTMLElement>("[data-thread-display-unit]")!;
        const rowStyle = getComputedStyle(threadRow);
        const rowRect = threadRow.getBoundingClientRect();
        return {
          left: rowRect.left + parseFloat(rowStyle.paddingLeft),
          right: rowRect.right - parseFloat(rowStyle.paddingRight),
          available: threadRow.clientWidth - parseFloat(rowStyle.paddingLeft) - parseFloat(rowStyle.paddingRight),
          ownRight: ownRect.right,
          ownBackground: ownStyle.backgroundColor,
          ownRadius: ownStyle.borderRadius,
          ownPadding: ownStyle.padding,
          pageOverflows: document.documentElement.scrollWidth > innerWidth,
          bubbles: rows.map((row) => {
            const bubble = row.querySelector<HTMLElement>("[data-assistant-selectable]")!.parentElement!;
            const style = getComputedStyle(bubble);
            const rect = bubble.getBoundingClientRect();
            const handle = row.firstElementChild!.firstElementChild!.getBoundingClientRect();
            const body = bubble.querySelector("[data-assistant-selectable]")!.getBoundingClientRect();
            return { left: rect.left, top: rect.top, width: rect.width, background: style.backgroundColor,
              radius: style.borderRadius, padding: style.padding, handleBottom: handle.bottom,
              handleLeft: handle.left, bodyLeft: body.left };
          }),
        };
      });
      expect(layout.pageOverflows).toBe(false);
      expect(Math.abs(layout.ownRight - layout.right)).toBeLessThan(1);
      expect(layout.bubbles[0].width).toBeLessThan(layout.bubbles[1].width);
      for (const bubble of layout.bubbles) {
        expect(Math.abs(bubble.left - layout.left)).toBeLessThan(1);
        expect(bubble.width).toBeLessThanOrEqual(Math.min(layout.available * 0.85, 576) + 1);
        expect(bubble.background).toBe(layout.ownBackground);
        expect(bubble.radius).toBe(layout.ownRadius);
        expect(bubble.padding).toBe(layout.ownPadding);
        expect(bubble.handleBottom).toBeLessThan(bubble.top);
        expect(Math.abs(bubble.handleLeft - bubble.bodyLeft)).toBeLessThan(1);
      }

      const row = page.locator("[data-thread-display-unit]").filter({ has: page.getByText("@mira", { exact: true }) });
      await row.hover();
      await row.getByRole("button", { name: "Message actions", exact: true }).click();
      await expect(page.locator("[data-message-block-menu]")).toBeVisible();
      await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
      if (width < 768) await page.keyboard.press("Escape");
      await (width < 768 ? row : page.locator("[data-message-block-menu]")).getByRole("button", { name: "Copy", exact: true }).click();
      await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe("Looks good.");
    });
  }
}

for (const width of [1280, 390]) {
  test(`message version actions keep role alignment at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/browser/fixture.html?case=message-version-actions");

    const userRow = page.locator("[data-thread-display-unit]")
      .filter({ has: page.getByText("hello", { exact: true }) });
    const assistantRow = page.locator("[data-thread-display-unit]")
      .filter({ has: page.getByText("Assistant response", { exact: true }) });
    const userActions = userRow.locator("[data-message-version-actions]");
    const assistantActions = assistantRow.locator("[data-message-version-actions]");

    await expect(userActions).toHaveCount(1);
    await expect(assistantActions).toHaveCount(1);
    await expect(userActions.getByRole("button", { name: "Edit", exact: true })).toBeVisible();
    await expect(userActions.getByRole("button", { name: "Fork", exact: true })).toBeVisible();
    await expect(assistantActions.getByRole("button", { name: "Edit", exact: true })).toBeVisible();
    await expect(assistantActions.getByRole("button", { name: "Retry reply", exact: true })).toBeVisible();
    await expect(assistantActions.getByRole("button", { name: "Fork", exact: true })).toBeVisible();

    const layout = await page.getByRole("main", { name: "Message version actions" }).evaluate((main) => {
      const userRow = [...main.querySelectorAll<HTMLElement>("[data-thread-display-unit]")]
        .find((row) => row.textContent?.includes("hello"))!;
      const assistantRow = [...main.querySelectorAll<HTMLElement>("[data-thread-display-unit]")]
        .find((row) => row.textContent?.includes("Assistant response"))!;
      const userBubble = userRow.querySelector<HTMLElement>("[data-user-text-bubble]")!;

      const measureActions = (row: HTMLElement) => {
        const actions = row.querySelector<HTMLElement>("[data-message-version-actions]")!;
        const rowStyle = getComputedStyle(row);
        const actionStyle = getComputedStyle(actions);
        const rowRect = row.getBoundingClientRect();
        const actionRect = actions.getBoundingClientRect();
        const buttons = [...actions.querySelectorAll<HTMLElement>("button")]
          .map((button) => button.getBoundingClientRect());
        return {
          rowLeft: rowRect.left + parseFloat(rowStyle.paddingLeft),
          rowRight: rowRect.right - parseFloat(rowStyle.paddingRight),
          actionTop: actionRect.top,
          actionContentLeft: actionRect.left + parseFloat(actionStyle.paddingLeft),
          actionContentRight: actionRect.right - parseFloat(actionStyle.paddingRight),
          actionPaddingLeft: parseFloat(actionStyle.paddingLeft),
          actionPaddingRight: parseFloat(actionStyle.paddingRight),
          groupLeft: Math.min(...buttons.map((button) => button.left)),
          groupRight: Math.max(...buttons.map((button) => button.right)),
        };
      };

      return {
        user: measureActions(userRow),
        assistant: measureActions(assistantRow),
        userBubbleBottom: userBubble.getBoundingClientRect().bottom,
        pageOverflows: document.documentElement.scrollWidth > innerWidth,
      };
    });

    expect(layout.pageOverflows).toBe(false);
    expect(layout.user.groupRight).toBe(layout.user.actionContentRight);
    expect(Math.abs(layout.user.actionContentRight - (layout.user.rowRight - layout.user.actionPaddingRight))).toBeLessThan(2);
    expect(layout.assistant.groupLeft).toBe(layout.assistant.actionContentLeft);
    expect(Math.abs(layout.assistant.actionContentLeft - (layout.assistant.rowLeft + layout.assistant.actionPaddingLeft))).toBeLessThan(2);
    expect(layout.user.actionTop).toBeGreaterThanOrEqual(layout.userBubbleBottom);
  });
}
