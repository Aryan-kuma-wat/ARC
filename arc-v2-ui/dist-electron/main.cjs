"use strict";
const { app, BrowserWindow, globalShortcut, ipcMain } = require("electron");
const path = require("path");
process.env.NODE_ENV !== "production";
const VITE_DEV_SERVER_URL = process.env.VITE_DEV_SERVER_URL;
let win;
function createWindow() {
  win = new BrowserWindow({
    width: 900,
    height: 700,
    frame: false,
    transparent: true,
    alwaysOnTop: true,
    resizable: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      nodeIntegration: false,
      contextIsolation: true
    }
  });
  if (VITE_DEV_SERVER_URL) {
    win.loadURL(VITE_DEV_SERVER_URL);
    win.webContents.openDevTools({ mode: "detach" });
  } else {
    win.loadFile(path.join(__dirname, "../dist/index.html"));
  }
  win.hide();
  win.center();
}
function toggleWindow() {
  if (!win) return;
  if (win.isVisible()) {
    win.hide();
  } else {
    win.show();
    win.focus();
    win.webContents.send("window-shown");
  }
}
app.whenReady().then(() => {
  createWindow();
  const registered = globalShortcut.register("CommandOrControl+K", toggleWindow);
  if (!registered) {
    console.error("Failed to register global shortcut");
  }
  console.log("ARC V2 UI ready. Press Ctrl+K to toggle.");
});
ipcMain.on("send-command", (event, command) => {
  console.log("Command received:", command);
  setTimeout(() => {
    win.webContents.send("arc-response", `✓ launched: ${command}`);
  }, 500);
});
ipcMain.on("close-window", () => {
  if (win) {
    win.hide();
  }
});
app.on("will-quit", () => {
  globalShortcut.unregisterAll();
});
app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});
