/**
 * 04.12 출처 연결 오류의 화면 조각. 04.01 요약과 05.03 답변 원문 칸이 같이 쓴다.
 * 감사(SOURCE_LINK_ERROR)와 오류 기록(04.12 · SOURCE_OPEN_ERROR)은 부르는 화면이 남긴다.
 *
 * markBroken(link): ③ 문제가 된 출처 링크에 ' | 연결 오류'
 * drawSourceError(stage, { missing }): ④ 원문 칸 안의 상태(문서 없음은 아이콘만)
 * sourceErrorNotice({ missing, actions, ref }): ① 안내 · ⑥ ⑦ 동작 · ② 문의번호
 */
import { t } from '../i18n.js';
import { h, icon, notice } from './ui.js';

export function markBroken(link) {
    if (!link?.classList.contains('source-link')) return;
    link.classList.add('source-link--error');
    if (link.querySelector('.source-link__broken')) return;
    const mark = h('span', { class: 'source-link__broken' }, ` | ${t('mediup.cite.broken')}`);
    link.insertBefore(mark, link.firstChild?.nextSibling || null);
}

export function drawSourceError(stage, { missing }) {
    stage.removeAttribute('aria-busy');
    stage.replaceChildren(h('div', { class: 'cl-source__error', dataset: { sourceError: missing ? 'document' : 'page' } },
        h('span', { class: 'cl-source__error-icon' }, icon('circle-alert')),
        missing ? null : h('h3', { class: 'cl-source__error-title' }, t('clinician.source.error_title')),
        missing ? null : h('p', { class: 'cl-source__error-text' }, t('clinician.source.error_text'))));
}

export function sourceErrorNotice({ missing, actions = [], ref = null }) {
    return [
        notice({ tone: 'error', children: t(missing ? 'clinician.source.error_no_doc' : 'clinician.source.error_banner') }),
        actions.length ? h('div', { class: 'cl-source-alert__actions' }, actions) : null,
        ref,
    ].filter(Boolean);
}
