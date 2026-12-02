// Verify with VeriFi - context menu only. No host permissions, no content
// scripts, no background reading of pages: the extension sees text only when
// the user right-clicks a selection and picks "Verify with VeriFi".
const DEFAULT_BASE = "http://localhost:8000";
const MAX_CHARS = 1000;

function createMenu() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "verifi-verify", title: "Verify with VeriFi", contexts: ["selection"] });
  });
}
chrome.runtime.onInstalled.addListener(createMenu);
chrome.runtime.onStartup.addListener(createMenu);

chrome.contextMenus.onClicked.addListener(async (info) => {
  if (info.menuItemId !== "verifi-verify" || !info.selectionText) return;
  const { baseUrl } = await chrome.storage.sync.get({ baseUrl: DEFAULT_BASE });
  let target;
  try {
    target = new URL("/verify", baseUrl);
  } catch {
    chrome.runtime.openOptionsPage();
    return;
  }
  // The selection travels in the URL fragment (#...), which browsers never
  // send to the server, so it stays out of query strings and server logs.
  // The page reads it, removes it from the address bar, and waits for the
  // user to press "Check claim".
  target.hash = "claim=" + encodeURIComponent(info.selectionText.trim().slice(0, MAX_CHARS));
  chrome.tabs.create({ url: target.href });
});
