/** 승인 전 임상 결과의 복사 시도. 편집 칸의 일반 복사 동작은 유지한다. */
import { t } from '../i18n.js';
import { h, link } from './dom.js';
import * as screenEvents from './events.js';

export function guardDraftCopy(container, destination, beforeApproval = () => true) {
    let notice;
    document.addEventListener('copy', (event) => {
        if (!container.isConnected || !beforeApproval()) return;
        if (event.target.closest?.('input,textarea,[contenteditable="true"]')) return;
        const selection = document.getSelection();
        if (!selection || selection.isCollapsed || !selection.rangeCount) return;
        if (!selection.getRangeAt(0).intersectsNode(container)) return;
        event.preventDefault();
        screenEvents.result('COPY_BLOCKED', false, { reasonCode: 'APPROVAL_REQUIRED' });
        if (!notice?.isConnected) {
            notice = h('div.mu-notice.mu-notice--warning', { role: 'alert', tabindex: -1, id: 'mu-draft-copy-warning' },
                h('div', {}, h('p.mu-notice__title', {}, t('mediup.copy.before_title')), h('p', {}, t('mediup.copy.before_body')),
                    destination ? h('a.mu-btn.mu-btn--sm', { href: link(destination) }, t('mediup.copy.go_approve')) : null));
            container.before(notice);
        }
        notice.focus();
    });
}
