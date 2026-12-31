/**
 * 03.01 · 03.02b 목록 위 공지(운영콘솔 ADM 08.03 이 게시). 역할 구분 없이 같은 공지를 본다.
 * 진행 중 장애 먼저, 예정 점검 다음(서버 순서). [닫기]는 그 판만 닫고 고쳐 게시하면 다시 보인다.
 * 공지는 기능을 막지 않는다(TEST-NOTICE-01): 조회나 닫기가 실패해도 목록은 그대로 쓴다.
 * 서버: GET /api/v1/clinician/notices, POST /api/v1/clinician/notices/{id}/dismiss {version}.
 */

import { t } from '../i18n.js';
import { api } from './http.js';
import { stamp } from './case-frame.js';
import { h, iconButton, notice } from './ui.js';

const NOTICES = '/api/v1/clinician/notices';
const TYPE_KEYS = {
    MAINTENANCE: 'clinician.list_notice.maintenance',
    INCIDENT: 'clinician.list_notice.incident',
};

/** 목록 화면 머리: 제목과 오른쪽 동작 한 줄, 그 아래 전폭 범위 문장(03.01 · 03.02b) */
export function listHead(title, scope, ...actions) {
    return h('div', { class: 'cl-cases__head' },
        h('div', { class: 'cl-cases__head-line' },
            h('h1', { class: 'cl-cases__title' }, title),
            h('div', { class: 'cl-cases__head-actions' }, ...actions)),
        h('p', { class: 'cl-cases__scope' }, scope));
}

function period(item) {
    const start = stamp(item.startAt);
    if (!start) return '';
    return item.endAt
        ? t('clinician.list_notice.period', { start, end: stamp(item.endAt) })
        : t('clinician.list_notice.since', { start });
}

function banner(item, host) {
    const text = [t(TYPE_KEYS[item.type] || TYPE_KEYS.MAINTENANCE), period(item), item.impact]
        .filter(Boolean).join(' | ');
    const node = notice({ tone: item.type === 'INCIDENT' ? 'warning' : 'info', heading: item.title, children: text });
    node.classList.add('cl-list-notice');
    node.dataset.notice = item.id;
    node.append(iconButton({
        label: t('clinician.list_notice.close'), icon: 'x',
        onClick: async () => {
            node.remove();
            if (!host.childElementCount) host.hidden = true;
            await api(`${NOTICES}/${encodeURIComponent(item.id)}/dismiss`, { method: 'POST', body: { version: item.version } });
        },
    }));
    return node;
}

/** 목록 위 공지 자리. 공지가 없거나 불러오지 못하면 비워 둔다 */
export function listNotices() {
    const host = h('div', { class: 'cl-list-notices' });
    host.hidden = true;
    api(NOTICES).then((result) => {
        const items = result.ok ? result.data?.items || [] : [];
        host.replaceChildren(...items.map((item) => banner(item, host)));
        host.hidden = !items.length;
    });
    return host;
}
