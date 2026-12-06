// Clicking the toolbar icon opens the side panel. Everything else happens in panel.js.
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(console.error);
