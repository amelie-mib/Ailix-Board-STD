/**
 * 02.05 직접 링크 접근 불가(화면 A). 권한 없음, 삭제, 존재하지 않음, 다른 기관 접수 건은 모두 같은 화면이다.
 * 환자 이름, 접수 건 존재 여부, 이전 환자의 화면은 보이지 않는다. 문의번호만 복사할 수 있다.
 * 화면 B · B-1 · C(삭제 요청된 접수 건)는 03.05 삭제 요청과 함께 묶음 3 에서 붙인다.
 */

import { t } from '../i18n.js';
import { h, actionBar, button, notice } from './ui.js';

export function mount(panel) {
    const data = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    const ref = typeof data.ref === 'string' ? data.ref : '-';
    const copied = h('div', { 'aria-live': 'polite' });
    const copy = button({
        variant: 'secondary', size: 'sm', label: t('clinician.error.copy_ref'),
        onClick: async () => {
            try {
                await navigator.clipboard.writeText(ref);
                copied.replaceChildren(notice({ tone: 'success', children: t('clinician.error.ref_copied') }));
            } catch {
                copied.replaceChildren();
            }
        },
    });
    const right = [];
    // ⑤ [다시 로그인]: 세션 만료가 원인일 때만
    if (data.expired) right.push(button({ variant: 'secondary', size: 'sm', label: t('clinician.action.login_again'), onClick: () => location.assign('/mediup/login') }));
    right.push(button({ variant: 'primary', size: 'sm', label: t('clinician.action.open_cases'), onClick: () => location.assign('/mediup/cases') }));
    panel.replaceChildren(h('div', { class: 'cl-unavailable' },
        h('div', { class: 'cl-unavailable__body' },
            h('div', { class: 'cl-auth__heading' },
                h('h1', { class: 'cl-auth__title' }, t('clinician.unavailable.title')),
                h('p', { class: 'cl-auth__text' }, t('clinician.unavailable.text')),
            ),
            h('div', { class: 'cl-unavailable__card' },
                h('p', { class: 'cl-auth__text' }, t('clinician.unavailable.hidden')),
                h('dl', { class: 'cl-unavailable__ref' },
                    h('dt', {}, t('clinician.unavailable.ref_label')),
                    h('dd', {}, ref),
                    copy,
                ),
                copied,
            ),
        ),
        actionBar({ right }),
    ));
}
