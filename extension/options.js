const DEFAULT_BASE = "http://localhost:8000";
const input = document.getElementById("base");
const status = document.getElementById("status");

chrome.storage.sync.get({ baseUrl: DEFAULT_BASE }, ({ baseUrl }) => { input.value = baseUrl; });

document.getElementById("form").addEventListener("submit", (e) => {
  e.preventDefault();
  let url;
  try {
    url = new URL(input.value.trim());
    if (!["http:", "https:"].includes(url.protocol)) throw new Error();
  } catch {
    status.textContent = "Enter a full http(s) address, e.g. https://verifi.example.com";
    status.className = "error";
    return;
  }
  chrome.storage.sync.set({ baseUrl: url.origin }, () => {
    status.textContent = `Saved. Selections will open ${url.origin}/verify`;
    status.className = "";
  });
});
