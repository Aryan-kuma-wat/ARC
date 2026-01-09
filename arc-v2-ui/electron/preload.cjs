const { contextBridge, ipcRenderer } = require('electron');

// Expose IPC methods to renderer (secure bridge)
contextBridge.exposeInMainWorld('arcAPI', {
    sendCommand: (command) => ipcRenderer.send('send-command', command),
    onResponse: (callback) => ipcRenderer.on('arc-response', (event, data) => callback(data)),
    onWindowShown: (callback) => ipcRenderer.on('window-shown', callback),
    closeWindow: () => ipcRenderer.send('close-window')
});
