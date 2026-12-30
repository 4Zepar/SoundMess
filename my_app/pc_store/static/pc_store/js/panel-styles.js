// Only a direct radio visit defers these sheets. Their load handlers apply them.
const deferred = document.querySelectorAll('head link[data-panel-style][media="print"]');
export const panelStylesReady = Promise.all(Array.from(deferred, link => new Promise(resolve => {
    link.addEventListener('load', resolve, { once: true });
    link.addEventListener('error', resolve, { once: true });
})));

export async function panelTriggerReady(trigger) {
    trigger.focus({ preventScroll: true });
    await panelStylesReady;
    return trigger.isConnected && document.activeElement === trigger;
}
