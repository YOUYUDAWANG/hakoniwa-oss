// 桌面壳要等今天和管家两份数据回来才把根节点挂上文档。
// 固定等 2.5 秒再读，机器一忙读到的就是空，点穿桌面应用的巡检会偶发失败。
export const DESKTOP_ROOT = '.nijika-os-root';
export const DESKTOP_ROOT_TIMEOUT_MS = 20_000;

export async function whenDesktopRoot(page) {
  await page.waitForSelector(DESKTOP_ROOT, { timeout: DESKTOP_ROOT_TIMEOUT_MS });
}
