/**
 * 08.01 인쇄 · 08.02 파일 만들기 · 08.03 다운로드가 함께 쓰는 틀.
 * 가운데: 제목과 안내, 승인본 상자(읽기 전용), 대상 범위, 업무 목적(병원 설정 03.03a ④).
 * 오른쪽 칸: 승인한 범위만 담긴 미리보기(머리말 세 줄 + 절 본문, 출처 표기 포함).
 */

import { t, withLang } from '../i18n.js';
import { api } from './http.js';
import { confirmPatientFirst, handleAuthFailure } from './session.js';
import { stateView } from './states.js';
import { h, icon, metaText, notice, selectBox, statusBadge } from './ui.js';
import { API, casePath, crumbs, named, outlineEntries, patientBar, sidebar, stamp } from './case-frame.js';

export function pageRef() {
    const page = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    const query = new URLSearchParams(location.search);
    return { ref: page.caseRef, seq: Number(query.get('seq')) || null };
}

/** 승인본 번호가 주소에 없으면 06.07 이 보여 준 현재 승인본 */
export async function currentSeq(ref) {
    const result = await api(`${API}/${encodeURIComponent(ref)}/approval`);
    if (handleAuthFailure(result) || confirmPatientFirst(result, ref)) return null;
    return result.ok ? result.data.approval.seq : 0;
}

/** 첫 조회 실패: 승인본 없음 · 권한 · 정책 꺼짐 · 오류. 처리했으면 true */
export function failed(main, result, { titleKey, retry }) {
    if (handleAuthFailure(result) || confirmPatientFirst(result, pageRef().ref)) return true;
    if (result.ok) return false;
    const code = result.error?.code;
    if (code === 'NO_APPROVAL') {
        stateView(main, { kind: 'empty', title: t('clinician.output.no_approval') });
        return true;
    }
    if (result.status === 403) {
        stateView(main, { kind: 'forbidden', title: t(code === 'POLICY_DISABLED' ? titleKey.off : titleKey.forbidden) });
        return true;
    }
    if (result.status === 404 || result.status === 410) {
        const next = new URL('/mediup/unavailable', location.href);
        if (result.error?.ref) next.searchParams.set('ref', result.error.ref);
        location.replace(withLang(next.pathname + next.search));
        return true;
    }
    stateView(main, {
        kind: result.status === 0 ? 'offline' : 'error', title: t(titleKey.failed), errorRef: result.error?.ref,
        actions: retry ? [retry] : [],
    });
    return true;
}

export function frame(ref, data, crumbKey) {
    patientBar(data.patient);
    crumbs(data.displayNo, crumbKey, 'clinician.approval.title');
    sidebar({
        ref, current: 'review', toc: outlineEntries(data.outline), documents: data.counts.listed || null, chat: data.settings.chat,
        chatReady: data.counts.done > 0, review: data.review || { draft: null, approval: null },
    });
}

/** 세로 막대로 나눈 한 줄. 막대는 꾸밈이라 읽어 주지 않는다 */
export function barLine(parts, className = 'cl-out__meta', as = 'p') {
    const line = h(as, { class: className });
    parts.filter(Boolean).forEach((part, i) => {
        if (i) line.append(h('span', { class: 'cl-review__divider', 'aria-hidden': 'true' }));
        line.append(h('span', {}, part));
    });
    return line;
}

/** 문구 속 ' | ' 를 세로 막대로 바꿔 그린다 */
export function barText(text, className, as) {
    return barLine(text.split(' | '), className, as);
}

/** ② 승인본 정보(읽기 전용). note 는 화면마다 다른 12px 안내 */
export function approvalBox(approval, note) {
    const meta = barLine([
        t('clinician.output.approver', { name: approval.attester }),
        stamp(approval.approvedAt),
        basisText(approval.documents, approval.excluded),
    ]);
    return h('section', { class: 'cl-out__approval', 'aria-labelledby': 'cl-out-approval' },
        h('div', { class: 'cl-out__approval-head' },
            h('h2', { class: 'cl-out__approval-name', id: 'cl-out-approval' }, t('clinician.output.approval')),
            statusBadge({ tone: 'neutral', children: t('clinician.approval.read_only') })),
        meta,
        metaText({ as: 'p', children: note }));
}

let fieldSeq = 0;

/** 12-16 PO 6: '기준 문서 {n}건(제외 {m})', 제외가 0이면 괄호를 뺀다(06.07 · 07.02 · 08.01 같게) */
function basisText(n, m) {
    return m ? t('clinician.basis.documents_excluded', { n, m }) : t('clinician.basis.documents', { n });
}
export function field(labelText, control, extra = null) {
    const id = `cl-out-field-${++fieldSeq}`;
    control.id = id;
    const box = control.tagName === 'SELECT' ? selectBox(control) : control;
    return h('div', { class: 'cl-out__field' }, h('label', { class: 'cl-out__label', for: id }, labelText), box, extra);
}

/** ② 대상 범위: 승인본 전체 또는 절 하나 */
export function scopeField(sections, value, onChange) {
    const select = h('select', { class: 'cl-out__select' });
    select.append(h('option', { value: '' }, t('clinician.output.scope_all', { n: sections.length })));
    sections.forEach((s, i) => select.append(h('option', { value: s.sectionId }, `${s.number || i + 1}. ${named(s.title)}`)));
    select.value = value || '';
    select.addEventListener('change', () => onChange(select.value || null));
    return field(t('clinician.output.scope'), select);
}

/**
 * 업무 목적. rule = REQUIRED · OPTIONAL · OFF(숨김). 기타는 직접 입력.
 * state = { purpose, other }. 고른 값은 생성 중 · 실패 뒤 다시 시도에도 그대로 둔다(D-02).
 */
// 업무 목적 이름. 카탈로그 키를 글자 그대로 둔다
const PURPOSE_LABELS = {
    CARE: 'clinician.output.purpose.CARE',
    EXPLAIN: 'clinician.output.purpose.EXPLAIN',
    PATIENT: 'clinician.output.purpose.PATIENT',
    TRANSFER: 'clinician.output.purpose.TRANSFER',
    OTHER: 'clinician.output.purpose.OTHER',
};

export function purposeField(rule, purposes, state, labelKey, onChange) {
    if (rule === 'OFF') return null;
    const select = h('select', { class: 'cl-out__select', 'aria-required': rule === 'REQUIRED' ? 'true' : undefined });
    select.append(h('option', { value: '' }, t('clinician.output.purpose_pick')));
    for (const code of purposes) select.append(h('option', { value: code }, t(PURPOSE_LABELS[code] || 'clinician.output.purpose.OTHER')));
    select.value = state.purpose || '';
    // 고르기 전의 '목적 선택'은 자리 글자라 회색으로 보인다
    const shade = () => select.classList.toggle('cl-out__select--empty', !select.value);
    shade();
    const other = h('input', {
        type: 'text', class: 'cl-out__input', maxlength: '120',
        'aria-label': t('clinician.output.purpose_other'), placeholder: t('clinician.output.purpose_other'),
        hidden: state.purpose !== 'OTHER',
    });
    other.value = state.other || '';
    select.addEventListener('change', () => {
        state.purpose = select.value || null;
        shade();
        other.hidden = state.purpose !== 'OTHER';
        onChange();
    });
    other.addEventListener('input', () => { state.other = other.value; onChange(); });
    const label = t(labelKey) + (rule === 'REQUIRED' ? t('clinician.output.required_mark') : '');
    return field(label, select, other);
}

export function purposeMissing(rule, state) {
    if (rule !== 'REQUIRED') return false;
    return !state.purpose || (state.purpose === 'OTHER' && !(state.other || '').trim());
}

export function purposeBody(rule, state) {
    if (rule === 'OFF' || !state.purpose) return {};
    return { purpose: state.purpose, otherPurpose: state.purpose === 'OTHER' ? (state.other || '') : '' };
}

/** 미리보기 쪽: 제목, 머리말 세 줄(12px), 구분선, 절 제목과 줄 */
export function sheet(text, seq) {
    const lines = text.replace(/\n+$/, '').split('\n');
    const head = lines.slice(0, 3).filter(Boolean);
    const body = h('div', { class: 'cl-out__sheet-body' });
    let block = null;
    for (const line of lines.slice(3)) {
        if (!line.trim()) { block = null; continue; }
        if (!block) {
            block = h('div', { class: 'cl-out__sheet-section' });
            body.append(block);
            block.append(h('p', { class: 'cl-out__sheet-title' }, line));
            continue;
        }
        block.append(h('p', { class: 'cl-out__sheet-line' }, line));
    }
    return h('article', { class: 'cl-out__sheet' },
        h('h3', { class: 'cl-out__sheet-name' }, t('clinician.output.sheet_title', { n: seq })),
        h('div', { class: 'cl-out__sheet-head' }, head.map((line) => h('p', {}, line))),
        h('hr', { class: 'cl-out__sheet-rule' }),
        body);
}

/** 오른쪽 칸. state = loading · ready · failed. info 는 머리 둘째 줄의 파일 정보('PDF 2쪽', 아는 때만) */
export function previewPane(pane, { titleKey, state, text, seq, footKey, retry, info }) {
    let content;
    if (state === 'loading') {
        content = h('div', { class: 'cl-out__sheet-wrap', 'aria-busy': 'true' });
        stateView(content, { kind: 'loading', title: t('clinician.output.preview_loading') });
    } else if (state === 'failed') {
        content = h('div', { class: 'cl-out__sheet-wrap' },
            notice({ tone: 'error', urgent: true, heading: t('clinician.output.preview_failed'), children: t('clinician.output.preview_failed_text') }),
            retry || null);
    } else {
        content = h('div', { class: 'cl-out__sheet-wrap', tabindex: '0', role: 'region', 'aria-labelledby': 'cl-out-preview' }, sheet(text, seq));
    }
    pane.replaceChildren(h('section', { class: 'cl-pane cl-pane--source', 'aria-labelledby': 'cl-out-preview' },
        h('div', { class: 'cl-pane__head' },
            h('div', { class: 'cl-pane__heading' },
                h('div', { class: 'cl-source__title' }, icon('file-text'), h('h2', { class: 'cl-pane__title', id: 'cl-out-preview' }, t(titleKey))),
                barLine([t('clinician.output.sheet_title', { n: seq }), info], 'cl-out__pane-info'))),
        content,
        h('p', { class: 'cl-out__pane-foot' }, t(footKey))));
}

export function approvalPath(ref, seq) {
    return casePath(ref, `/approvals?seq=${seq}`);
}
