const { app, BrowserWindow, globalShortcut, ipcMain } = require('electron');
const path = require('path');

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
            preload: path.join(__dirname, 'preload.cjs'),
            nodeIntegration: false,
            contextIsolation: true
        }
    });

    // Load the app
    if (process.env.VITE_DEV_SERVER_URL || process.argv.includes('--dev')) {
        // Development mode - load from Vite dev server
        win.loadURL(process.env.VITE_DEV_SERVER_URL || 'http://localhost:5173');
        win.webContents.openDevTools({ mode: 'detach' });
    } else {
        // Production mode -load from dist
        win.loadFile(path.join(__dirname, '../dist/index.html'));
    }

    // Start hidden (will show on Ctrl+K)
    win.hide();

    // Center window
    win.center();
}

function toggleWindow() {
    if (!win) return;

    if (win.isVisible()) {
        win.hide();
    } else {
        win.show();
        win.focus();
        win.webContents.send('window-shown');
    }
}

app.whenReady().then(() => {
    createWindow();

    // Register global shortcut Ctrl+K
    const registered = globalShortcut.register('CommandOrControl+K', toggleWindow);

    if (!registered) {
        console.error('Failed to register global shortcut');
    }

    console.log('ARC V2 UI ready. Press Ctrl+K to toggle.');
});

// IPC Handlers
ipcMain.on('send-command', (event, command) => {
    console.log('Command received:', command);

    // TODO: Send to ARC Python engine
    // For now, send mock response
    setTimeout(() => {
        win.webContents.send('arc-response', `✓ launched: ${command}`);
    }, 500);
});

ipcMain.on('close-window', () => {
    if (win) {
        win.hide();
    }
});

// Cleanup
app.on('will-quit', () => {
    globalShortcut.unregisterAll();
});

app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') {
        app.quit();
    }
});
