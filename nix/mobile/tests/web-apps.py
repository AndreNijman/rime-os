"""The shipped Chromium: its user agent differs from the plain one by "Mobile" alone, and it can start Widevine."""
import sys
import tempfile
from playwright.sync_api import sync_playwright

shipped, plain, agent = sys.argv[1:4]
WIDEVINE = """async () => {
  try {
    const access = await navigator.requestMediaKeySystemAccess("com.widevine.alpha", [{ initDataTypes: ["cenc"],
      audioCapabilities: [{ contentType: 'audio/mp4; codecs="mp4a.40.2"', robustness: "SW_SECURE_CRYPTO" }] }]);
    await access.createMediaKeys();
    return "yes";
  } catch (error) { return error.name; }
}"""


def ask(play, browser, args=()):
    with tempfile.TemporaryDirectory() as profile:
        context = play.chromium.launch_persistent_context(
            profile, executable_path=browser, headless=False, chromium_sandbox=False, args=["--headless=new", *args],
        )
        tab = context.pages[0]
        # Media keys need a secure origin; nothing leaves the sandbox.
        context.route("**/*", lambda route: route.fulfill(body="<p>x", content_type="text/html"))
        tab.goto("https://example.org/")
        found = tab.evaluate("navigator.userAgent"), tab.evaluate(WIDEVINE)
        context.close()
        return found


with sync_playwright() as play:
    own, without = ask(play, plain)
    sent, with_module = ask(play, shipped, [f"--user-agent={agent}"])
    # Chromium names every 64-bit Linux x86_64 in its user agent, an ARM one included.
    processor = agent.split("Linux ")[1].split(")")[0]
    expected = own.replace("HeadlessChrome", "Chrome").replace("x86_64", processor).replace(" Safari/", " Mobile Safari/")
    assert sent == expected, (sent, expected)
    assert with_module == "yes", with_module
    assert without == "NotSupportedError", f"a Chromium without the module answered {without}: this proves nothing"
print("the user agent and Widevine are as documented")
