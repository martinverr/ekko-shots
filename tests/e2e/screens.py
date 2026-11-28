# capture fixed states of ekko-shots-dev into /out/<tag>/ for a before/after pixel diff: python screens.py TAG
import sys, time
from playwright.sync_api import sync_playwright
tag = sys.argv[1]
B = "http://localhost:8097"
out = f"/out/{tag}"
import os; os.makedirs(out, exist_ok=True)
def shots(page, name):
    page.wait_for_timeout(900)
    page.screenshot(path=f"{out}/{name}.png", full_page=False)
with sync_playwright() as p:
    br = p.chromium.launch()
    for scheme in ("light", "dark"):
        for vw, vh, dev in ((1913, 900, "pc"), (390, 844, "phone")):
            ctx = br.new_context(viewport={"width": vw, "height": vh}, color_scheme=scheme, reduced_motion="reduce")
            pg = ctx.new_page()
            pre = f"{dev}-{scheme}"
            pg.goto(B + "/"); shots(pg, f"{pre}-home")
            pg.goto(B + "/?q=the"); shots(pg, f"{pre}-search")
            pg.goto(B + "/?kind=text"); shots(pg, f"{pre}-text")
            first = pg.goto(B + "/") and pg.locator(".cell").first.get_attribute("data-id")
            pg.goto(B + f"/s/{first}"); shots(pg, f"{pre}-viewer")
            pg.goto(B + "/"); pg.wait_for_timeout(300)
            pg.locator(".cell-link").first.click(); shots(pg, f"{pre}-preview")
            pg.keyboard.press("ArrowRight"); shots(pg, f"{pre}-preview-next")
            pg.keyboard.press("Escape"); pg.wait_for_timeout(400)
            pg.locator(".filter-btn").click(); shots(pg, f"{pre}-filters")
            pg.keyboard.press("Escape")
            pg.locator("[data-select]").first.dispatch_event("click"); shots(pg, f"{pre}-select")
            ctx.close()
    br.close()
print("captured", tag)
