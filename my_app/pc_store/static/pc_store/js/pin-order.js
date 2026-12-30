export function installPinOrder(move) {
    let drag, scrollFrame = 0, suppressClick = false;

    function clearTarget() {
        if (drag?.target) delete drag.target.dataset.dropSide;
        if (drag) drag.target = null;
    }

    function locate() {
        const target = document.elementFromPoint(drag.x, drag.y)?.closest('[data-pin-id]');
        clearTarget();
        if (!target || target === drag.row || target.parentElement !== drag.region) return;
        const rect = target.getBoundingClientRect();
        const rowRect = drag.row.getBoundingClientRect();
        const sameLine = Math.abs(rowRect.top - rect.top) < rect.height / 2;
        const offset = sameLine ? drag.x - rect.left - rect.width / 2 : drag.y - rect.top - rect.height / 2;
        const forward = Boolean(drag.row.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING);
        const after = Math.abs(offset) < 3 ? forward : offset > 0;
        target.dataset.dropSide = after ? 'after' : 'before';
        drag.target = target;
    }

    function autoscroll() {
        if (!drag?.active) return;
        const rect = drag.scroller.getBoundingClientRect();
        const distance = drag.y < rect.top + 36 ? drag.y - rect.top - 36
            : Math.max(0, drag.y - rect.bottom + 36);
        if (distance && drag.x >= rect.left && drag.x <= rect.right) {
            drag.scroller.scrollTop += Math.max(-12, Math.min(12, distance / 3));
            locate();
        }
        scrollFrame = requestAnimationFrame(autoscroll);
    }

    function finish(commit) {
        if (!drag) return;
        const { row, target, active, pointerId } = drag;
        const side = target?.dataset.dropSide;
        clearTarget();
        drag = null;
        cancelAnimationFrame(scrollFrame);
        row.classList.remove('is-dragging');
        if (row.hasPointerCapture(pointerId)) row.releasePointerCapture(pointerId);
        if (!active) return;
        suppressClick = true;
        setTimeout(() => { suppressClick = false; }, 0);
        if (commit && target) move(row, target, side);
    }

    document.addEventListener('pointerdown', event => {
        const row = event.target.closest('[data-pin-id]');
        if (!row || drag || !event.isPrimary || event.button !== 0 || event.target.closest('[data-unpin]')) return;
        if (event.pointerType !== 'mouse' && !event.target.closest('[data-pin-grip]')) return;
        drag = { row, region: row.parentElement, scroller: row.closest('.sidebar-pins > [data-pin-region], #workspace'),
            pointerId: event.pointerId, startX: event.clientX, startY: event.clientY };
    });
    document.addEventListener('dragstart', event => { if (event.target.closest('[data-pin-id]')) event.preventDefault(); });
    document.addEventListener('pointermove', event => {
        if (drag?.pointerId !== event.pointerId) return;
        drag.x = event.clientX;
        drag.y = event.clientY;
        if (!drag.active) {
            if (Math.hypot(drag.x - drag.startX, drag.y - drag.startY) < 5) return;
            if (!drag.row.isConnected) { finish(false); return; }
            drag.active = true;
            drag.row.setPointerCapture(event.pointerId);
            drag.row.classList.add('is-dragging');
            if (drag.scroller) scrollFrame = requestAnimationFrame(autoscroll);
        }
        locate();
    });
    document.addEventListener('pointerup', event => { if (drag?.pointerId === event.pointerId) finish(true); });
    document.addEventListener('pointercancel', event => { if (drag?.pointerId === event.pointerId) finish(false); });
    window.addEventListener('blur', () => finish(false));
    document.addEventListener('click', event => {
        if (suppressClick) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && drag) { finish(false); return; }
        const grip = event.target.closest('[data-pin-grip]');
        if (!grip || !['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const row = grip.closest('[data-pin-id]');
        const before = event.key === 'ArrowUp' || event.key === 'Home';
        const target = event.key === 'Home' ? row.parentElement.firstElementChild : event.key === 'End'
            ? row.parentElement.lastElementChild : before ? row.previousElementSibling : row.nextElementSibling;
        if (target?.dataset.pinId && target !== row) move(row, target, before ? 'before' : 'after');
    });
}
