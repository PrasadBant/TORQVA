// Clicks a control of the 3D twin's toolbar by test id. Controls inside a menu (View, Display, Overlay, Quality) are not on screen until that menu is open.
export async function tool(page, id) {
  const item = page.getByTestId(id);
  if (!(await item.isVisible())) await page.locator('.tq-t3-menuwrap').filter({ has: item }).getByRole('button', { expanded: false }).first().click();
  await item.click();
  if (await page.locator('.tq-t3-menuwrap [aria-expanded="true"]').count()) await page.keyboard.press('Escape');
}

/** Selects a component by id through the search field of the side panel; '' clears the selection. */
export async function pick(page, id) {
  if (!id) { const x = page.getByTestId('twin-close'); if (await x.count()) await x.click(); return; }
  await page.getByTestId('twin-search').fill(id); await page.getByTestId(`twin-tree-${id}`).click();
  if (await page.getByTestId('twin-search-clear').count()) await page.getByTestId('twin-search-clear').click();
}
