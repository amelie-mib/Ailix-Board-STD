/**
 * 04.08a 좁은 화면(1280px 미만)의 원문 겹침 칸. 04.01 요약과 05.03 답변이 같이 쓴다.
 *
 * openOverlay({ layout, background, onClosed, onWiden }): 배경을 inert 로 막고 Esc · 브라우저 뒤로를
 *   [원문 닫기]로 받는다. 이미 열려 있으면(다음 출처) 기록을 더 쌓지 않고 닫을 때 할 일만 바꾼다.
 *   화면이 1280px 이상으로 넓어지면 겹침을 걷고 onWiden 을 부른다.
 * closeOverlay(): [원문 닫기] · Esc. overlayOpen(): 지금 겹침인가.
 * overlayPane({...}): ① 축약 환자 줄 ② 머리 ③ 출발 맥락 안내 ④ 원문 ⑤ ⑥ ⑦ 동작 줄.
 */
import { t } from '../i18n.js';
import { button, h, icon } from './ui.js';

export const OVERLAY_BELOW = 1280;
export const isNarrow = () => window.innerWidth < OVERLAY_BELOW;

let active = null;
export const overlayOpen = () => Boolean(active);

const shell = () => [document.getElementById('cl-sidebar'), document.querySelector('.cl-header'), document.getElementById('cl-crumbs'), document.getElementById('cl-fixed')];

export function openOverlay(options) {
    if (active) { active.options = options; return; }
    const nodes = [...options.background, ...shell()].filter(Boolean);
    const onKey = (event) => {
        if (event.key !== 'Escape' || event.defaultPrevented) return;
        event.preventDefault();
        closeOverlay();
    };
    const onPop = () => {
        const { options: current, widened, layout } = active;
        window.removeEventListener('keydown', onKey);
        window.removeEventListener('popstate', onPop);
        window.removeEventListener('resize', onResize);
        for (const node of nodes) node.removeAttribute('inert');
        layout.classList.remove('cl-overlay-open');
        active = null;
        if (widened) current.onWiden(); else current.onClosed();
    };
    const onResize = () => {
        if (isNarrow() || active.closing) return;
        active.widened = true;
        closeOverlay();
    };
    active = { options, layout: options.layout, onPop };
    window.addEventListener('keydown', onKey);
    window.addEventListener('popstate', onPop);
    window.addEventListener('resize', onResize);
    history.pushState({ panel: 'overlay' }, '');
    options.layout.classList.add('cl-overlay-open');
    for (const node of nodes) node.setAttribute('inert', '');
}

export function closeOverlay() {
    if (!active || active.closing) return;
    active.closing = true;
    if (history.state?.panel === 'overlay') history.back(); else active.onPop();
}

/** ① 이름, 성별/나이, 생년월일, 접수 번호, 환자 확인 상태(등록번호 없음) */
function patientStrip(displayNo) {
    const parts = [...(document.getElementById('cl-fixed')?.children || [])]
        .filter((node) => !node.classList.contains('cl-fixed__mrn')).map((node) => node.cloneNode(true));
    const number = h('span', { class: 'cl-fixed__mrn' },
        h('span', { class: 'cl-fixed__divider', 'aria-hidden': 'true' }),
        h('span', { class: 'cl-fixed__label' }, t('clinician.overlay.case')),
        h('span', { class: 'cl-fixed__num' }, String(displayNo ?? '').padStart(3, '0')));
    // 환자 확인 상태는 늘 마지막 칸이다(case-frame.js patientBar)
    parts.splice(Math.max(parts.length - 1, 0), 0, number);
    return h('div', { class: 'cl-overlay__patient' }, parts);
}

/** next: 같은 주장에 연결된 다른 문서가 있을 때만 [다음 출처](⑦) */
export function overlayPane({ displayNo, doc, page, from, toolbar, stage, onWide, next }) {
    let forward = null;
    if (next) {
        forward = button({ variant: 'secondary', size: 'sm', label: t('clinician.chat.next_source'), onClick: next });
        forward.append(icon('chevron-right', 12));
    }
    return h('section', { class: 'cl-pane cl-pane--source cl-pane--overlay', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'cl-source-title' },
        patientStrip(displayNo),
        h('h2', { class: 'cl-pane__title', id: 'cl-source-title', tabindex: '-1' }, t('clinician.source.overlay_title', { doc, page })),
        h('div', { class: 'cl-overlay__from' }, icon('info', 14), h('span', {}, from)),
        toolbar,
        stage,
        h('div', { class: 'cl-overlay__foot' },
            button({ variant: 'secondary', size: 'sm', label: t('clinician.source.close'), onClick: closeOverlay }),
            button({ variant: 'secondary', size: 'sm', label: t('clinician.document.full_source'), onClick: onWide }),
            forward));
}
