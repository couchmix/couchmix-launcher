'use strict';
// The page's whole view of the outside: send a command to the supervisor
// ("sup") or couchmix-input ("input"), write a log record, and hear every
// message from either (and "main" for the window's own news).
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('couchmix', {
  send: (to, msg) => ipcRenderer.send('send', to, msg),
  log: (kind, fields) => ipcRenderer.send('log', kind, fields || {}),
  listen: (cb) => {
    ipcRenderer.on('msg', (_e, src, msg) => cb(src, msg));
    ipcRenderer.send('ready');
  },
});
