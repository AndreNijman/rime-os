"""WhatsApp's phone layout, launched from the shipped package's extension, on a stand-in page.

The stand-in has only the ids and data-testid values phone.css selects, on panes sized the way WhatsApp Web sizes
them (748 px minimum). It proves the rules, not that WhatsApp still uses those names: docs/nixos/whatsapp.md.
"""
import sys
from playwright.sync_api import sync_playwright

chromium, extension = sys.argv[1:3]
WIDTH, HEIGHT, KEYBOARD, NAV = 432, 888, 480, 56


def page(chat=False, details=False, drawer=False):
    items = lambda n: "".join("<div><button>x</button></div>" for _ in range(n))
    main = '<div id="main" tabindex="0"><header>Jo Example</header></div>' if chat else "<p>Get WhatsApp</p>"
    return f"""<!doctype html><html><head><style>
      html, body, #app, [data-testid=wa-web-main-screen] {{ margin: 0; height: 100% }}
      .row {{ position: relative; display: flex; min-width: 748px; min-height: 512px; height: 100%; overflow: hidden }}
      .pane {{ position: relative; overflow: hidden; height: 100% }}
      .one {{ flex: 0 0 45%; max-width: 45% }} .two {{ flex-grow: 1 }}
      [data-testid=chatlist-header] {{ width: 64px; flex: none }}
      [data-testid=chatlist-header] div {{ display: flex; flex-direction: column }}
      .drawers {{ position: absolute; display: flex; width: 100%; height: 100%; pointer-events: none }}
      [data-testid=drawer-left] {{ margin-inline-start: 64px }}
    </style></head><body><div id="app"><div data-testid="wa-web-main-screen"><div class="row">
      <header data-testid="chatlist-header"><div>
        <div data-testid="navbar-primary-section"><div>{items(5)}</div></div>
        <div data-testid="navbar-footer-section"><div>{items(2)}</div></div></div></header>
      <div class="drawers"><div data-testid="drawer-left" class="pane one">{"<p>Settings</p>" if drawer else ""}</div></div>
      <div class="pane one" id="first"><div id="side">chats</div></div>
      <div class="pane two" id="second">{main}</div>
      <div class="pane" data-testid="drawer-right">{"<p>Contact info</p>" if details else ""}</div>
    </div></div></div></body></html>"""


def box(tab, selector):
    found = tab.locator(selector).bounding_box()
    return tuple(round(found[k]) for k in ("x", "y", "width", "height")) if found else None


def check(tab, show):
    list_height = HEIGHT - NAV
    show()
    assert box(tab, "#first") == (0, 0, WIDTH, list_height), ("chat list", box(tab, "#first"))
    assert box(tab, "[data-testid=chatlist-header]") == (0, list_height, WIDTH, NAV)
    buttons = [b.bounding_box() for b in tab.locator("[data-testid=chatlist-header] button").all()]
    assert len(buttons) == 7
    assert all(b["width"] >= 44 and b["height"] >= 48 for b in buttons), buttons
    assert all(a["x"] + a["width"] <= b["x"] + 1 for a, b in zip(buttons, buttons[1:])), buttons
    assert buttons[0]["x"] >= 0 and buttons[-1]["x"] + buttons[-1]["width"] <= WIDTH, buttons
    assert not tab.locator("#rime-back").is_visible(), "a back button with no chat open"

    show(drawer=True)
    assert box(tab, "[data-testid=drawer-left]") == (0, 0, WIDTH, list_height)

    show(chat=True)
    assert box(tab, "#second") == (0, 0, WIDTH, HEIGHT), ("open chat", box(tab, "#second"))
    assert not tab.locator("#first").is_visible() and not tab.locator("[data-testid=chatlist-header]").is_visible()
    tab.set_viewport_size({"width": WIDTH, "height": KEYBOARD})
    assert box(tab, "#second") == (0, 0, WIDTH, KEYBOARD), "the chat does not shrink for the keyboard"
    tab.set_viewport_size({"width": WIDTH, "height": HEIGHT})

    # Both ways back reach the page as the Escape its own shortcut listens for, and only that.
    tab.evaluate("""() => { window.keys = []; const main = document.querySelector('#main'); main.focus();
      main.addEventListener('keydown', (e) => keys.push(e.key + e.which)) }""")
    tab.tap("#rime-back")
    assert tab.evaluate("keys.splice(0)") == ["Escape27"]
    assert tab.evaluate("document.activeElement.id") == "main", "the back button took the focus"
    tab.keyboard.press("Alt+ArrowLeft")
    assert tab.evaluate("keys.splice(0)") == ["Alt18", "Escape27"]
    tab.keyboard.press("ArrowLeft")
    assert tab.evaluate("keys.splice(0)") == ["ArrowLeft37"]

    show(chat=True, details=True)
    assert box(tab, "[data-testid=drawer-right]") == (0, 0, WIDTH, HEIGHT)
    assert not tab.locator("#rime-back").is_visible(), "the back button covers the details' own"

    show(chat=True)
    tab.set_viewport_size({"width": 1200, "height": 800})
    assert box(tab, "[data-testid=chatlist-header]") == (0, 0, 64, 800), "a wide window was changed"
    assert not tab.locator("#rime-back").is_visible()
    tab.set_viewport_size({"width": WIDTH, "height": HEIGHT})


def run(play, profile, args):
    context = play.chromium.launch_persistent_context(
        profile, executable_path=chromium, headless=False, chromium_sandbox=False, has_touch=True,
        args=["--headless=new", *args], ignore_default_args=["--disable-extensions"],
        viewport={"width": WIDTH, "height": HEIGHT},
    )
    tab = context.pages[0]
    body = {}
    # Nothing leaves the sandbox: the stand-in answers for WhatsApp's address, which the extension is limited to.
    context.route("**/*", lambda route: route.fulfill(body=body["html"], content_type="text/html"))

    def show(**state):
        body["html"] = page(**state)
        tab.goto("https://web.whatsapp.com/")

    try:
        check(tab, show)
    finally:
        context.close()


with sync_playwright() as play:
    run(play, "with", [f"--load-extension={extension}"])
    print("the phone layout and both ways back work")
    try:
        run(play, "without", [])
    except AssertionError as error:
        assert "chat list" in str(error), error
        print("refused: the same page without the extension")
    else:
        sys.exit("FAIL: the page passes without the extension, so this proves nothing")
