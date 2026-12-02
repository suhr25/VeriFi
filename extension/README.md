# Verify with VeriFi - browser extension (Manifest V3)

Right-click selected text → **Verify with VeriFi** → VeriFi's `/verify` page opens in a new tab with the selection in the claim box. Nothing is checked until you press **Check claim**.

## Install (Chrome, Edge, Brave)
1. Open `chrome://extensions` and switch on **Developer mode**.
2. Click **Load unpacked** and choose this `extension/` folder.
3. Click the extension's icon (or *Details → Extension options*) and set the VeriFi address - `http://localhost:8000` for local development, or your deployed URL.

## Privacy and permissions
- `contextMenus` - adds the right-click item. `storage` - remembers the VeriFi address.
- No host permissions, no content scripts, no background reading of pages, no network requests of its own. The extension sees text only when you choose the menu item.
- The selection is passed in the URL fragment (`/verify#claim=…`). Browsers never send fragments to servers, so it doesn't reach query strings or server logs. The page removes it from the address bar as soon as it reads it.
- Selections are capped at 1,000 characters.
