const {contextBridge, ipcRenderer} = require('electron');

let reportClick = false;
window.addEventListener('click', event => {
 if (!event.isTrusted || !event.target?.closest?.('#bug-report')) return;
 reportClick = true;
 setTimeout(() => {reportClick = false;}, 0);
}, true);

contextBridge.exposeInMainWorld('dmtCaptureBugReport', () => {
 if (!reportClick) return Promise.reject(new Error('BUG_REPORT_CLICK_REQUIRED'));
 reportClick = false;
 return ipcRenderer.invoke('bug-report:client-capture');
});
