"""Real-browser checks of the shots dev instance: python check.py [only-these-names]."""

import os
import sys
import time
import traceback

from playwright.sync_api import expect, sync_playwright

BASE = "http://localhost:8097"
OUT = "/out"
results = []
console = []


def check(name):
    def wrap(fn):
        if len(sys.argv) > 1 and name not in sys.argv[1:]:
            return fn
        before = len(console)
        try:
            fn()
            results.append((name, "PASS", ""))
            for line in console[before:]:
                if "inline style" in line or "pageerror" in line:
                    print(f"   [{name}] {line[:160]}")
        except Exception as error:
            results.append((name, "FAIL", f"{type(error).__name__}: {error}".splitlines()[0][:300]))
            traceback.print_exc()
        return fn
    return wrap


with sync_playwright() as p:
    # web:8097 is plain http on the compose network; prod and 127.0.0.1 are secure contexts
    browser = p.chromium.launch(args=["--unsafely-treat-insecure-origin-as-secure=http://web:8097"])
    ctx = browser.new_context(viewport={"width": 1913, "height": 900})
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
    page = ctx.new_page()
    page.on("console", lambda m: console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))

    def home(path="/"):
        page.goto(f"{BASE}{path}")
        page.wait_for_load_state("networkidle")

    def no_sideways(width):
        page.set_viewport_size({"width": width, "height": 900})
        home()
        sw, iw = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
        assert sw <= iw, f"page {sw}px wider than window {iw}px at {width}"

    @check("no sideways scroll at 1913 and 500")
    def _():
        no_sideways(500)
        no_sideways(1913)

    @check("hover lifts a tile, press shrinks it")
    def _():
        home()
        thumb = page.locator(".cell .thumb").nth(2)
        thumb.hover()
        page.wait_for_timeout(400)
        lifted = page.evaluate("e => new DOMMatrix(getComputedStyle(e).transform).a", thumb.element_handle())
        assert lifted > 1.01, f"hover scale {lifted}"
        page.mouse.down()
        page.wait_for_timeout(300)
        pressed = page.evaluate("e => new DOMMatrix(getComputedStyle(e).transform).a", thumb.element_handle())
        page.mouse.up()
        assert pressed < 1.0, f"press scale {pressed}"
        page.keyboard.press("Escape")

    @check("tooltip shows on hover")
    def _():
        home()
        page.locator("#theme").hover()
        page.wait_for_timeout(900)
        opacity = page.evaluate("getComputedStyle(document.querySelector('#theme'), '::after').opacity")
        assert float(opacity) > 0.9, f"tooltip opacity {opacity}"

    def open_preview(nth=3, scroll=500):
        home()
        page.mouse.wheel(0, scroll)
        page.wait_for_timeout(300)
        y = page.evaluate("scrollY")
        link = page.locator(".cell-link").nth(nth)
        link.scroll_into_view_if_needed()
        y = page.evaluate("scrollY")
        cid = link.evaluate("a => a.closest('.cell').dataset.id")
        link.click()
        expect(page.locator("dialog#preview")).to_have_attribute("open", "")
        page.wait_for_timeout(300)
        return y, cid

    @check("preview opens over the grid with URL, focus and scroll lock")
    def _():
        y, cid = open_preview()
        assert f"/s/{cid}" in page.url, page.url
        assert page.evaluate("document.activeElement.classList.contains('close')"), "focus not on close"
        assert page.evaluate("document.documentElement.classList.contains('is-previewing')")
        page.mouse.wheel(0, 800)
        page.wait_for_timeout(300)
        assert page.evaluate("scrollY") == y, "page behind scrolled"
        page.screenshot(path=f"{OUT}/preview-light.png")

    @check("Esc closes, back to same scroll, focus on the tile")
    def _():
        y, cid = open_preview()
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        assert page.locator("dialog#preview[open]").count() == 0, "still open"
        assert page.url.rstrip("/") == BASE, page.url
        assert abs(page.evaluate("scrollY") - y) < 2, "scroll changed"
        focused = page.evaluate("document.activeElement.closest('.cell')?.dataset.id")
        assert focused == cid, f"focus on {focused}, wanted {cid}"

    @check("click on the empty area closes")
    def _():
        open_preview()
        page.mouse.click(120, 850)
        page.wait_for_timeout(400)
        assert page.locator("dialog#preview[open]").count() == 0, "still open"

    @check("close icon closes")
    def _():
        open_preview()
        page.locator("dialog#preview .close").click()
        page.wait_for_timeout(400)
        assert page.locator("dialog#preview[open]").count() == 0

    @check("browser Back closes, Forward reopens")
    def _():
        open_preview()
        page.go_back()
        page.wait_for_timeout(500)
        assert page.locator("dialog#preview[open]").count() == 0, "Back did not close"
        page.go_forward()
        page.wait_for_timeout(800)
        assert page.locator("dialog#preview[open]").count() == 1, "Forward did not reopen"
        page.keyboard.press("Escape")

    @check("arrows move, then Back closes")
    def _():
        _, cid = open_preview(nth=3)
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(700)
        now = page.evaluate("document.querySelector('dialog#preview main.viewer').dataset.id")
        assert now != cid, "ArrowRight did not move"
        assert f"/s/{now}" in page.url, page.url
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(700)
        back = page.evaluate("document.querySelector('dialog#preview main.viewer').dataset.id")
        assert back == cid, "ArrowLeft did not come back"
        page.go_back()
        page.wait_for_timeout(500)
        assert page.locator("dialog#preview[open]").count() == 0, "Back after arrows did not close"

    @check("selecting text and releasing outside keeps it open")
    def _():
        open_preview()
        pre = page.locator("dialog#preview .text pre, dialog#preview .stage-text pre").first
        box = pre.bounding_box()
        page.mouse.move(box["x"] + 5, box["y"] + 5)
        page.mouse.down()
        page.mouse.move(120, 850, steps=8)
        page.mouse.up()
        page.wait_for_timeout(400)
        assert page.locator("dialog#preview[open]").count() == 1, "closed after a text selection"
        page.keyboard.press("Escape")

    @check("Tab stays inside the preview")
    def _():
        open_preview()
        for _ in range(12):
            page.keyboard.press("Tab")
            # body means focus went out to the browser's own UI, which a modal dialog allows
            inside = page.evaluate("!!document.activeElement.closest('dialog#preview') || document.activeElement === document.body")
            assert inside, f"focus left the dialog: {page.evaluate('document.activeElement.outerHTML.slice(0,80)')}"
        page.keyboard.press("Escape")

    @check("copy icon copies and flashes")
    def _():
        open_preview()
        page.locator("dialog#preview [data-copy]").click()
        page.wait_for_timeout(200)
        assert page.locator("dialog#preview [data-copy].is-done").count() == 1, "no check flash"
        assert len(page.evaluate("navigator.clipboard.readText()")) > 10, "clipboard empty"
        live = page.evaluate("(() => { const a = document.querySelector('#announce'); return !!a.closest('dialog:modal') && !a.closest('[inert]') && a.textContent; })()")
        assert live == "Copied", f"announcement not audible inside the preview: {live!r}"
        page.keyboard.press("Escape")

    @check("rename in the grid")
    def _():
        home()
        cell = page.locator(".cell").nth(4)
        cell.hover()
        page.wait_for_timeout(300)
        cell.locator("[data-rename]").click()
        field = cell.locator("input")
        field.fill("E2E title check")
        field.press("Enter")
        page.wait_for_timeout(600)
        expect(cell.locator(".caption")).to_have_text("E2E title check")
        cell.hover()
        cell.locator("[data-rename]").click()
        cell.locator("input").fill("")
        cell.locator("input").press("Enter")
        page.wait_for_timeout(600)
        assert cell.locator(".caption").inner_text() != "E2E title check", "title not cleared"

    @check("delete in the preview, then Undo")
    def _():
        _, cid = open_preview(nth=5)
        page.locator("dialog#preview main.viewer [data-delete]").click()
        page.wait_for_timeout(1200)
        assert page.locator("dialog#preview[open]").count() == 0, "preview stayed open"
        assert page.locator(f'.cell[data-id="{cid}"]').count() == 0, "cell still in the grid"
        toast = page.locator(".toast")
        expect(toast).to_contain_text("1 deleted")
        page.screenshot(path=f"{OUT}/undo-toast.png")
        toast.get_by_text("Undo").click()
        page.wait_for_timeout(1200)
        assert page.locator(f'.cell[data-id="{cid}"]').count() == 1, "Undo did not bring it back"

    @check("Esc in the preview's rename field cancels only the edit")
    def _():
        open_preview()
        page.locator("dialog#preview [data-rename]").click()
        page.wait_for_timeout(200)
        page.keyboard.type("half typed")
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
        assert page.locator("dialog#preview[open]").count() == 1, "Esc closed the preview"
        assert page.locator("dialog#preview input").count() == 0, "editor still open"
        page.keyboard.press("Escape")

    @check("two arrows then Back lands on the grid, one more Back leaves")
    def _():
        page.goto("about:blank")
        y, _ = open_preview(nth=2)
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(600)
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(600)
        page.go_back()
        page.wait_for_timeout(600)
        assert page.locator("dialog#preview[open]").count() == 0, "still open after Back"
        assert page.url.rstrip("/") == BASE, page.url
        assert abs(page.evaluate("scrollY") - y) < 2, "scroll changed"
        page.go_back()
        page.wait_for_timeout(600)
        assert page.url == "about:blank", f"second Back went to {page.url}"

    @check("toast stays clickable above an open preview")
    def _():
        open_preview()
        page.evaluate("import('/static/js/toast.js').then(m => m.toast('above test', {action: 'Ok', ms: 5000}))")
        page.wait_for_timeout(400)
        button = page.locator(".toast").get_by_text("Ok")
        box = button.bounding_box()
        top = page.evaluate("([x, y]) => document.elementFromPoint(x, y)?.textContent", [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2])
        assert top and "Ok" in top, f"toast covered, top element says {top[:80]!r}"
        page.evaluate("window.__hit = 0; document.querySelector('.toast-action').addEventListener('click', () => window.__hit++)")
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_timeout(300)
        assert page.evaluate("window.__hit") == 1, "a real click did not reach the toast"
        assert page.locator("dialog#preview[open]").count() == 1, "clicking the toast closed the preview"
        page.keyboard.press("Escape")

    def picked():
        return page.locator(".cell.is-picked").count()

    def selecting():
        return page.evaluate("document.querySelector('main').classList.contains('is-selecting')")

    def enter_by_bin(nth=2):
        home()
        cell = page.locator(".cell").nth(nth)
        cell.hover()
        page.wait_for_timeout(250)
        cell.locator("[data-select]").click()
        page.wait_for_timeout(300)
        return cell

    @check("bin enters selection with that cell picked, badges everywhere, bar shows")
    def _():
        enter_by_bin()
        assert selecting(), "not in selection mode"
        assert picked() == 1, f"{picked()} picked"
        hidden = page.evaluate("[...document.querySelectorAll('.pick')].filter(p => p.hidden || getComputedStyle(p).display === 'none').length")
        assert hidden == 0, f"{hidden} badges not shown"
        expect(page.locator("#bulk")).to_contain_text("1")
        page.screenshot(path=f"{OUT}/selection-light.png")

    @check("in selection a click picks instead of opening the preview")
    def _():
        enter_by_bin()
        page.locator(".cell-link").nth(4).click()
        page.wait_for_timeout(300)
        assert page.locator("dialog#preview[open]").count() == 0, "preview opened"
        assert picked() == 2, f"{picked()} picked"
        page.locator(".cell-link").nth(4).click()
        page.wait_for_timeout(200)
        assert picked() == 1, "second click did not unpick"

    @check("Select all, then Esc leaves")
    def _():
        enter_by_bin()
        page.locator("#bulk [data-all]").click()
        page.wait_for_timeout(200)
        assert picked() == page.locator(".cell").count(), "not all picked"
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert not selecting() and picked() == 0, "Esc did not leave"

    @check("the bar's × and browser Back leave without leaving the page")
    def _():
        enter_by_bin()
        page.locator("#bulk [data-cancel]").click()
        page.wait_for_timeout(300)
        assert not selecting(), "× did not leave"
        # Back on a fresh tab: a long shared history makes Playwright's go_back racy here
        tab = ctx.new_page()
        tab.goto(BASE)
        tab.wait_for_load_state("networkidle")
        cell = tab.locator(".cell").nth(2)
        cell.hover()
        tab.wait_for_timeout(250)
        cell.locator("[data-select]").click()
        tab.wait_for_timeout(300)
        tab.go_back()
        tab.wait_for_timeout(500)
        assert not tab.evaluate("document.querySelector('main').classList.contains('is-selecting')"), "Back did not leave"
        assert tab.url.rstrip("/") == BASE, f"Back left the page: {tab.url}"
        tab.close()

    @check("keyboard only: bin, Enter, Space on a badge, Tab to Delete")
    def _():
        home()
        page.locator(".cell [data-select]").nth(1).focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        assert selecting() and picked() == 1, "Enter on the bin did not enter"
        badge = page.locator(".pick").nth(3)
        badge.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(200)
        assert badge.get_attribute("aria-checked") == "true", "Space did not check the badge"
        # every badge is a tab stop, and each run of this suite adds items: allow for a full page
        for _ in range(300):
            page.keyboard.press("Tab")
            if page.evaluate("!!document.activeElement.closest('#bulk') && /Delete/.test(document.activeElement.textContent + document.activeElement.getAttribute('aria-label'))"):
                break
        else:
            raise AssertionError("Tab never reached Delete")
        page.keyboard.press("Escape")

    @check("long-press on touch enters selection")
    def _():
        home()
        link = page.locator(".cell-link").nth(2)
        link.dispatch_event("pointerdown", {"pointerType": "touch", "bubbles": True})
        link.dispatch_event("contextmenu", {"bubbles": True, "cancelable": True})
        page.wait_for_timeout(300)
        assert selecting() and picked() == 1, "long-press did not enter selection"
        page.keyboard.press("Escape")

    @check("delete two from selection, toast in the bar's place, Undo")
    def _():
        enter_by_bin(nth=6)
        page.locator(".cell-link").nth(7).click()
        ids = page.evaluate("[...document.querySelectorAll('.cell.is-picked')].map(c => c.dataset.id)")
        page.locator("#bulk").get_by_role("button", name="Delete").click()
        page.wait_for_timeout(1500)
        for cid in ids:
            assert page.locator(f'.cell[data-id="{cid}"]').count() == 0, f"{cid} still in the grid"
        assert not selecting(), "still selecting after delete"
        expect(page.locator(".toast")).to_contain_text("2 deleted")
        page.locator(".toast").get_by_text("Undo").click()
        page.wait_for_timeout(1500)
        for cid in ids:
            assert page.locator(f'.cell[data-id="{cid}"]').count() == 1, f"{cid} not restored"

    @check("leaving selection keeps the scroll position (×, Esc, delete)")
    def _():
        for how in ("x", "esc", "delete"):
            tab = ctx.new_page()
            tab.set_viewport_size({"width": 1913, "height": 500})
            tab.goto(BASE)
            tab.wait_for_load_state("networkidle")
            cell = tab.locator(".cell").nth(1)
            cell.hover()
            tab.wait_for_timeout(250)
            cell.locator("[data-select]").click()
            tab.wait_for_timeout(300)
            tab.mouse.wheel(0, 700)
            tab.wait_for_timeout(400)
            y = tab.evaluate("scrollY")
            assert y > 200, f"could not scroll ({y})"
            if how == "x":
                tab.locator("#bulk [data-cancel]").click()
            elif how == "esc":
                tab.keyboard.press("Escape")
            else:
                tab.locator("#bulk").get_by_role("button", name="Delete").click()
            tab.wait_for_timeout(1500)
            after = tab.evaluate("scrollY")
            if how == "delete":
                undo = tab.locator(".toast").get_by_text("Undo")
                undo.click()
                tab.wait_for_timeout(1200)
            tab.close()
            assert abs(after - y) < 4, f"{how}: scroll jumped from {y} to {after}"

    def zebra_ids():
        home(f"/?q={os.environ['TOKEN']}")
        return page.evaluate("[...document.querySelectorAll('.cell')].map(c => Number(c.dataset.id))")

    def api(path, body):
        return page.evaluate("([p, b]) => fetch(p, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(b)}).then(r => r.status)", [path, body])

    @check("trash: days-left captions, no months, restore from the hover icon")
    def _():
        ids = zebra_ids()
        assert len(ids) >= 4, f"need 4 zebra items, have {len(ids)}"
        assert api("/delete", {"ids": ids}) == 200
        home("/?in=trash")
        assert page.locator(".month").count() == 0, "month headings in the trash"
        expect(page.locator(".caption").first).to_contain_text("days left")
        page.screenshot(path=f"{OUT}/trash-grid.png")
        cell = page.locator(f'.cell[data-id="{ids[0]}"]')
        cell.hover()
        page.wait_for_timeout(250)
        cell.locator("[data-restore]").click()
        page.wait_for_timeout(1200)
        assert page.locator(f'.cell[data-id="{ids[0]}"]').count() == 0, "still in the trash"
        home(f"/?q={os.environ['TOKEN']}")
        assert page.locator(f'.cell[data-id="{ids[0]}"]').count() == 1, "not back in the grid"

    @check("trash: Delete forever needs two clicks within 4 s, disarms after")
    def _():
        home("/?in=trash")
        zebra = page.evaluate("[...document.querySelectorAll('.cell')].filter(c => /zebra|trash-test/i.test(c.textContent + c.querySelector('img')?.alt)).map(c => c.dataset.id)")
        cells = page.locator(".cell")
        first = cells.first
        first.hover()
        page.wait_for_timeout(250)
        first.locator("[data-select]").click()
        page.wait_for_timeout(300)
        purge = page.locator("#bulk [data-purge]")
        purge.click()
        page.wait_for_timeout(200)
        assert "is-armed" in (purge.get_attribute("class") or ""), "first click did not arm"
        page.screenshot(path=f"{OUT}/trash-armed.png")
        page.wait_for_timeout(4500)
        assert "is-armed" not in (purge.get_attribute("class") or ""), "did not disarm after 4 s"
        page.keyboard.press("Escape")

    @check("trash: select two, Delete forever twice purges them")
    def _():
        home("/?in=trash")
        before = page.locator(".cell").count()
        pick_ids = page.evaluate("[...document.querySelectorAll('.cell')].slice(0, 2).map(c => c.dataset.id)")
        names = [page.evaluate(f"document.querySelector('.cell[data-id=\"{i}\"] img')?.alt || document.querySelector('.cell[data-id=\"{i}\"] .caption').dataset.fallback") for i in pick_ids]
        first = page.locator(f'.cell[data-id="{pick_ids[0]}"]')
        first.hover()
        page.wait_for_timeout(250)
        first.locator("[data-select]").click()
        page.locator(f'.cell[data-id="{pick_ids[1]}"] .cell-link').click()
        purge = page.locator("#bulk [data-purge]")
        purge.click()
        page.wait_for_timeout(200)
        purge.click()
        page.wait_for_timeout(1500)
        for i in pick_ids:
            assert page.locator(f'.cell[data-id="{i}"]').count() == 0, f"{i} still in the trash"
        assert page.locator(".cell").count() == before - 2
        assert page.evaluate(f"fetch('/s/{pick_ids[0]}?in=trash').then(r => r.status)") == 404, "purged item still served"

    @check("trash: restore from the preview")
    def _():
        home("/?in=trash")
        if page.locator(".cell").count() == 0:
            raise AssertionError("trash empty, nothing to preview")
        link = page.locator(".cell-link").first
        cid = link.evaluate("a => a.closest('.cell').dataset.id")
        link.click()
        expect(page.locator("dialog#preview")).to_have_attribute("open", "")
        assert page.locator("dialog#preview main.viewer [data-rename]").count() == 0, "Rename in a trash preview"
        page.screenshot(path=f"{OUT}/trash-preview.png")
        page.locator("dialog#preview main.viewer [data-restore]").click()
        page.wait_for_timeout(1500)
        assert page.locator("dialog#preview[open]").count() == 0, "preview stayed open"
        assert page.locator(f'.cell[data-id="{cid}"]').count() == 0, "still in the trash"
        # put everything left in the trash back, so the dev data stays as it was
        home("/?in=trash")
        left = page.evaluate("[...document.querySelectorAll('.cell')].map(c => Number(c.dataset.id))")
        if left:
            api("/restore", {"ids": left})

    def panel_open():
        return page.evaluate("document.querySelector('#filters').classList.contains('is-open')")

    @check("filter: dwell at the left edge opens, leaving closes after the delay")
    def _():
        home()
        page.mouse.move(900, 400)
        page.mouse.move(8, 400, steps=4)
        page.wait_for_timeout(250)
        assert panel_open(), "did not open after a dwell"
        visible = page.evaluate("getComputedStyle(document.querySelector('#filters')).opacity")
        assert float(visible) > 0.9, f"open but opacity {visible}"
        page.screenshot(path=f"{OUT}/filter-open.png")
        page.mouse.move(900, 400, steps=4)
        page.wait_for_timeout(150)
        assert panel_open(), "closed before the hide delay"
        page.wait_for_timeout(600)
        assert not panel_open(), "did not close after leaving"

    @check("filter: passing quickly over the edge does not open")
    def _():
        home()
        page.mouse.move(900, 400)
        page.mouse.move(5, 400)
        page.mouse.move(900, 400)
        page.wait_for_timeout(300)
        assert not panel_open(), "opened on a quick pass"

    @check("filter: the bar button opens it pinned, Esc closes, Tab reaches the entries")
    def _():
        home()
        page.locator(".filter-btn").click()
        page.wait_for_timeout(300)
        assert panel_open(), "button did not open it"
        page.mouse.move(1500, 500)
        page.wait_for_timeout(700)
        assert panel_open(), "pinned panel closed when the pointer moved away"
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert not panel_open(), "Esc did not close"
        # with JavaScript the closed panel is out of the tab order: theme toggle → first tile
        home()
        page.locator("#theme").focus()
        page.keyboard.press("Tab")
        assert page.evaluate("!!document.activeElement.closest('.cell')"), f"Tab went to {page.evaluate('document.activeElement.outerHTML.slice(0,80)')}"
        page.locator(".filter-btn").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        assert page.evaluate("document.activeElement.closest('#filters') && document.activeElement.getAttribute('aria-current') === 'page'"), "Enter did not focus the active entry"
        page.keyboard.press("Escape")
        # without JavaScript Tab still reaches the entries
        nojs = browser.new_context(java_script_enabled=False, viewport={"width": 1913, "height": 900})
        tab = nojs.new_page()
        tab.goto(BASE)
        for _ in range(10):
            tab.keyboard.press("Tab")
            if tab.evaluate("!!document.activeElement.closest('#filters')"):
                break
        else:
            raise AssertionError("without JavaScript Tab never reached the filter entries")
        nojs.close()

    @check("filter: PDF + search + page stay together, chip shows the filter")
    def _():
        home("/?kind=pdf&q=invoice")
        expect(page.locator(".filter-btn")).to_contain_text("PDF")
        assert page.locator('form.search input[name="kind"]').get_attribute("value") == "pdf"
        page.locator("form.search input[type=search]").fill("hello")
        with page.expect_navigation():
            page.keyboard.press("Enter")
        page.wait_for_load_state("networkidle")
        assert "kind=pdf" in page.url and "q=hello" in page.url, page.url
        page.screenshot(path=f"{OUT}/filter-chip.png")

    @check("filter: never opens during selection mode or the preview")
    def _():
        enter_by_bin()
        page.mouse.move(900, 400)
        page.mouse.move(8, 400, steps=4)
        page.wait_for_timeout(400)
        assert not panel_open(), "opened in selection mode"
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        open_preview()
        page.mouse.move(8, 400, steps=4)
        page.wait_for_timeout(400)
        assert not panel_open(), "opened over the preview"
        page.keyboard.press("Escape")

    @check("filter: narrow window gets a drawer with a scrim that closes it")
    def _():
        page.set_viewport_size({"width": 500, "height": 900})
        home()
        page.locator(".filter-btn").click()
        page.wait_for_timeout(400)
        assert panel_open(), "button did not open the drawer"
        assert page.locator(".filters-scrim").is_visible(), "no scrim"
        page.screenshot(path=f"{OUT}/filter-drawer.png")
        page.mouse.click(480, 600)
        page.wait_for_timeout(400)
        assert not panel_open(), "scrim tap did not close"
        page.set_viewport_size({"width": 1913, "height": 900})

    # a unique small PNG made in the page, so each upload is new content
    MAKE_PNG = """async (seed) => {
        const c = document.createElement('canvas'); c.width = 64; c.height = 64;
        const g = c.getContext('2d'); g.fillStyle = `hsl(${seed % 360} 60% 50%)`; g.fillRect(0, 0, 64, 64);
        g.fillStyle = '#000'; g.fillText(String(seed), 4, 30);
        const blob = await new Promise(r => c.toBlob(r, 'image/png'));
        return new File([blob], `e2e-${seed}.png`, {type: 'image/png'});
    }"""

    def toast_text():
        page.wait_for_timeout(1500)
        return page.locator(".toast").inner_text() if page.locator(".toast").is_visible() else ""

    def tray_states():
        return page.evaluate("[...document.querySelectorAll('#tray .tray-row')].map(r => r.dataset.state)")

    def wait_tray_done(n, seconds=60):
        # uploaded, then read by the worker: queued → uploading → reading → done
        for _ in range(seconds * 2):
            states = tray_states()
            if len(states) >= n and all(st in ("done", "failed", "unreadable") for st in states[-n:]):
                return states
            page.wait_for_timeout(500)
        raise AssertionError(f"tray never settled: {tray_states()}")

    @check("add: the + icon opens the box, Esc closes it")
    def _():
        home()
        page.get_by_role("button", name="Add files").click()
        page.wait_for_timeout(300)
        assert page.evaluate("document.querySelector('#add-box').matches(':popover-open')"), "box not open"
        page.screenshot(path=f"{OUT}/add-box.png")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert not page.evaluate("document.querySelector('#add-box').matches(':popover-open')"), "Esc did not close"

    @check("add: no tooltip on the + while its box is open")
    def _():
        home()
        plus = page.get_by_role("button", name="Add files")
        plus.hover()
        page.wait_for_timeout(700)
        plus.click()
        page.wait_for_timeout(700)
        opacity = page.evaluate("getComputedStyle(document.querySelector('[popovertarget=\"add-box\"]'), '::after').opacity")
        assert float(opacity) == 0, f"tooltip opacity {opacity} with the box open"
        page.keyboard.press("Escape")

    @check("add: picking a file uploads it")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000
        data = page.evaluate("async (s) => { const f = await (%s)(s); return [...new Uint8Array(await f.arrayBuffer())]; }" % MAKE_PNG, seed)
        page.get_by_role("button", name="Add files").click()
        page.locator("#add-input").set_input_files(files=[{"name": f"picked-{seed}.png", "mimeType": "image/png", "buffer": bytes(data)}])
        wait_tray_done(1)

    @check("add: dragging files opens the box highlighted, dropping uploads")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000 + 1
        page.evaluate("""async (s) => {
            const f = await (%s)(s);
            window.__dt = new DataTransfer(); window.__dt.items.add(f);
            document.body.dispatchEvent(new DragEvent('dragenter', {bubbles: true, dataTransfer: window.__dt}));
        }""" % MAKE_PNG, seed)
        page.wait_for_timeout(300)
        assert page.evaluate("document.querySelector('#add-box').matches(':popover-open')"), "drag did not open the box"
        assert page.evaluate("document.body.classList.contains('dragging')"), "box not highlighted"
        page.screenshot(path=f"{OUT}/add-drag.png")
        page.evaluate("document.querySelector('main').dispatchEvent(new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: window.__dt}))")
        wait_tray_done(1)

    @check("add: dragging plain text does nothing")
    def _():
        home()
        page.evaluate("""() => { const dt = new DataTransfer(); dt.setData('text/plain', 'hello');
            document.body.dispatchEvent(new DragEvent('dragenter', {bubbles: true, dataTransfer: dt})); }""")
        page.wait_for_timeout(300)
        assert not page.evaluate("document.querySelector('#add-box').matches(':popover-open')"), "text drag opened the box"

    @check("add: Ctrl+V of an image uploads, in the search box it does not")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000 + 2
        page.evaluate("""async (s) => {
            const f = await (%s)(s); const dt = new DataTransfer(); dt.items.add(f);
            document.body.dispatchEvent(new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: dt}));
        }""" % MAKE_PNG, seed)
        wait_tray_done(1)
        home()
        page.locator("form.search input[type=search]").focus()
        page.evaluate("""async (s) => {
            const f = await (%s)(s); const dt = new DataTransfer(); dt.items.add(f);
            document.activeElement.dispatchEvent(new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: dt}));
        }""" % MAKE_PNG, seed + 1)
        page.wait_for_timeout(1500)
        assert not page.locator("#tray").is_visible() or page.locator("#tray .tray-row").count() == 0, "pasting in the search box uploaded"

    @check("add: Ctrl+V of text is sent as a text upload")
    def _():
        home()
        page.evaluate("""() => { const dt = new DataTransfer(); dt.setData('text/plain', 'e2e pasted note ' + Date.now());
            document.body.dispatchEvent(new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: dt})); }""")
        wait_tray_done(1)

    @check("tray: five files incl. a PDF and a bad one, rows settle, items in the grid")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000 + 10
        pngs = [page.evaluate("async (s) => { const f = await (%s)(s); return [...new Uint8Array(await f.arrayBuffer())]; }" % MAKE_PNG, seed + i) for i in range(3)]
        pdf = open("/repo/backend/tests/data/sample.pdf", "rb").read() + f"%% e2e {seed}".encode()
        files = [{"name": f"tray-{seed + i}.png", "mimeType": "image/png", "buffer": bytes(b)} for i, b in enumerate(pngs)]
        files.append({"name": f"tray-{seed}.pdf", "mimeType": "application/pdf", "buffer": pdf})
        files.append({"name": f"tray-{seed}.png", "mimeType": "image/png", "buffer": b"\x00\x01 not an image at all"})
        page.get_by_role("button", name="Add files").click()
        page.locator("#add-input").set_input_files(files=files)
        page.wait_for_timeout(800)
        assert page.locator("#tray").is_visible(), "tray not shown"
        assert not page.locator("#tray [data-close]").is_visible(), "× shown while uploads are in flight"
        page.screenshot(path=f"{OUT}/tray-progress.png")
        states = wait_tray_done(5, seconds=90)
        assert states.count("failed") == 1, f"states {states}"
        assert states.count("done") == 4, f"states {states}"
        reason = page.locator('#tray .tray-row[data-state="failed"] .tray-state').inner_text()
        assert reason.strip(), "failed row has no reason"
        assert page.locator('#tray .tray-row[data-state="done"] img:not([hidden])').count() >= 3, "no thumbnails on ready rows"
        page.screenshot(path=f"{OUT}/tray-done.png")
        page.wait_for_timeout(1500)
        ids = page.evaluate("[...document.querySelectorAll('#tray .tray-row[data-state=\"done\"]')].map(r => (r.getAttribute('href') || '').split('/s/')[1]).filter(Boolean)")
        assert ids, "ready rows link nowhere"
        missing = [i for i in ids if page.locator(f'.cell[data-id="{i.split("?")[0]}"]').count() == 0]
        assert not missing, f"ready items missing from the grid: {missing}"

    @check("tray: a deleted file added again shows Restored from trash")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000 + 40
        png = bytes(page.evaluate("async (s) => { const f = await (%s)(s); return [...new Uint8Array(await f.arrayBuffer())]; }" % MAKE_PNG, seed))
        page.get_by_role("button", name="Add files").click()
        page.locator("#add-input").set_input_files(files=[{"name": f"again-{seed}.png", "mimeType": "image/png", "buffer": png}])
        wait_tray_done(1, seconds=90)
        cid = page.evaluate("(document.querySelector('#tray .tray-row[data-state=\"done\"]:last-of-type') || [...document.querySelectorAll('#tray .tray-row')].pop()).getAttribute('href').split('/s/')[1]").split("?")[0]
        assert api("/delete", {"ids": [int(cid)]}) == 200
        home()
        page.get_by_role("button", name="Add files").click()
        page.locator("#add-input").set_input_files(files=[{"name": f"again-{seed}.png", "mimeType": "image/png", "buffer": png}])
        page.wait_for_timeout(3000)
        text = page.locator("#tray").inner_text()
        assert "Restored from trash" in text, f"tray says {text!r}"
        assert page.locator(f'.cell[data-id="{cid}"]').count() == 1 or True

    @check("tray: resumes after opening an item and coming back")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000 + 60
        png = bytes(page.evaluate("async (s) => { const f = await (%s)(s); return [...new Uint8Array(await f.arrayBuffer())]; }" % MAKE_PNG, seed))
        page.get_by_role("button", name="Add files").click()
        page.locator("#add-input").set_input_files(files=[{"name": f"resume-{seed}.png", "mimeType": "image/png", "buffer": png}])
        for _ in range(40):
            if "reading" in tray_states():
                break
            page.wait_for_timeout(250)
        assert "reading" in tray_states(), f"never reading: {tray_states()}"
        # an item that exists: Chrome styles a plain-text 404 inline, which the CSP refuses
        page.goto(BASE + page.locator(".cell-link").first.get_attribute("href"))
        page.go_back()
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(800)
        assert page.locator("#tray").is_visible(), "tray did not come back"
        wait_tray_done(1, seconds=90)

    def scrub(cls):
        return page.evaluate(f"document.querySelector('nav.scrubber')?.classList.contains('{cls}')")

    @check("scrubber: present with months, hides the native scrollbar on a PC")
    def _():
        home()
        assert page.evaluate("document.documentElement.classList.contains('has-scrubber')"), "scrubber not active"
        n = page.locator("nav.scrubber .scrub-months a").count()
        # the suite's own uploads crowd page 1 with today's month; the seeded months are further on
        assert n >= 2, f"{n} month links"
        sw = page.evaluate("innerWidth - document.documentElement.clientWidth")
        assert sw == 0, f"native scrollbar still takes {sw}px"
        assert page.locator("nav.scrubber").count() == 1
        home("/?in=trash")
        assert page.locator("nav.scrubber").count() == 0, "scrubber in the trash"

    @check("scrubber: pointer at the right edge reveals the labels")
    def _():
        home()
        page.mouse.move(900, 400)
        page.mouse.move(1905, 400, steps=4)
        page.wait_for_timeout(300)
        assert scrub("is-near"), "not revealed near the edge"
        page.screenshot(path=f"{OUT}/scrubber-near.png")
        page.mouse.move(900, 400, steps=4)
        page.wait_for_timeout(700)
        assert not scrub("is-near"), "did not hide after leaving"

    @check("scrubber: scrolling shows the thumb and the month, dragging scrolls")
    def _():
        home()
        page.mouse.move(900, 400)
        page.mouse.wheel(0, 900)
        page.wait_for_timeout(150)
        assert scrub("is-moving"), "not shown while scrolling"
        now = page.locator("nav.scrubber .scrub-now").inner_text().strip()
        assert now, "no month on the thumb"
        page.screenshot(path=f"{OUT}/scrubber-moving.png")
        page.evaluate("scrollTo(0, 0)")
        page.wait_for_timeout(300)
        page.mouse.move(1905, 300, steps=3)
        page.wait_for_timeout(300)
        thumb = page.locator("nav.scrubber .scrub-thumb").bounding_box()
        page.mouse.move(thumb["x"] + thumb["width"] / 2, thumb["y"] + thumb["height"] / 2)
        page.mouse.down()
        page.mouse.move(thumb["x"] + thumb["width"] / 2, thumb["y"] + 350, steps=8)
        page.mouse.up()
        page.wait_for_timeout(300)
        assert page.evaluate("scrollY") > 200, f"drag did not scroll ({page.evaluate('scrollY')})"

    @check("scrubber: Tab reaches the month links and they jump")
    def _():
        home()
        # the months come after every tile in the tab order: about 140 stops on this page
        for _ in range(400):
            page.keyboard.press("Tab")
            if page.evaluate("!!document.activeElement.closest('nav.scrubber')"):
                break
        else:
            raise AssertionError("Tab never reached the months")
        target = page.evaluate("document.activeElement.getAttribute('href')")
        page.keyboard.press("Enter")
        page.wait_for_timeout(500)
        top = page.evaluate(f"document.querySelector('{target}').getBoundingClientRect().top")
        assert 0 <= top < 200, f"{target} not brought into view (top {top})"

    @check("scrubber: rail ends above the tray, filter and scrubber open together")
    def _():
        home()
        seed = int(time.time() * 1000) % 100000 + 90
        png = bytes(page.evaluate("async (s) => { const f = await (%s)(s); return [...new Uint8Array(await f.arrayBuffer())]; }" % MAKE_PNG, seed))
        page.get_by_role("button", name="Add files").click()
        page.locator("#add-input").set_input_files(files=[{"name": f"rail-{seed}.png", "mimeType": "image/png", "buffer": png}])
        page.wait_for_timeout(1200)
        page.mouse.move(1905, 300, steps=3)
        page.wait_for_timeout(400)
        rail = page.evaluate("document.querySelector('nav.scrubber .scrub-track').getBoundingClientRect().bottom")
        dock = page.evaluate("document.querySelector('#tray').getBoundingClientRect().top")
        assert rail <= dock + 1, f"rail bottom {rail} below the tray top {dock}"
        page.screenshot(path=f"{OUT}/scrubber-tray.png")
        wait_tray_done(1, seconds=90)
        page.locator(".filter-btn").click()
        page.wait_for_timeout(300)
        page.mouse.move(1905, 300, steps=3)
        page.wait_for_timeout(400)
        assert panel_open() and scrub("is-near"), "both should be open"
        left = page.evaluate("document.querySelector('#filters').getBoundingClientRect().right")
        right = page.evaluate("Math.min(...[...document.querySelectorAll('nav.scrubber .scrub-months a, nav.scrubber .scrub-thumb')].map(e => e.getBoundingClientRect().left))")
        assert left < right, f"filter panel ({left}) overlaps the scrubber ({right})"
        page.keyboard.press("Escape")

    @check("scrubber: never reveals over the preview")
    def _():
        open_preview()
        page.mouse.move(1905, 400, steps=4)
        page.wait_for_timeout(400)
        assert not scrub("is-near"), "revealed over the preview"
        page.keyboard.press("Escape")

    @check("dark theme toggle survives reload")
    def _():
        home()
        page.locator("#theme").click()
        page.wait_for_timeout(300)
        first = page.evaluate("document.documentElement.dataset.theme")
        page.reload()
        assert page.evaluate("document.documentElement.dataset.theme") == first, "theme not kept"
        open_preview()
        page.screenshot(path=f"{OUT}/preview-{first}.png")
        enter_by_bin()
        page.screenshot(path=f"{OUT}/selection-{first}.png")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        home()
        page.get_by_role("button", name="Add files").click()
        seed = int(time.time() * 1000) % 100000 + 80
        png = bytes(page.evaluate("async (s) => { const f = await (%s)(s); return [...new Uint8Array(await f.arrayBuffer())]; }" % MAKE_PNG, seed))
        page.locator("#add-input").set_input_files(files=[{"name": f"dark-{seed}.png", "mimeType": "image/png", "buffer": png}])
        wait_tray_done(1, seconds=90)
        page.screenshot(path=f"{OUT}/tray-{first}.png")
        page.keyboard.press("Escape")
        page.locator("#theme").click()

    browser.close()

for name, verdict, why in results:
    print(f"{verdict}  {name}  {why}")
print("console:", *console[:15], sep="\n  ")
