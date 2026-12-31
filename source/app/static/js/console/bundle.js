/**
 * ADM 08.02 장애 분석 자료 확인과 반출
 *
 * 시스템관리자: 포함 항목(⑤ ⑥)을 고르고 ⑦ 병원 담당자 확인과 ⑧ 병원 승인 번호를 갖춘 뒤
 * [자료 생성 요청]. 둘 중 하나라도 없으면 버튼이 꺼져 있다(서버도 422). 생성 뒤 검사에
 * 걸리면 자료를 버리고 범위를 줄여 다시 만들게 한다.
 * 보안담당자: 반출 대기 자료를 승인하거나 사유를 적어 거절한다. 승인 전에는 내려받지 못한다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { badge, banner, button, dialog, failed, forbidden, h, loading, ready, toast } from './ui.js';
import { tiles } from './policy-ui.js';
import { clock } from './jobs.js';
import { downloadSealed } from './sealed.js';

const STATES = {
    AWAITING: ['console.bundle.s_awaiting', 'warning'],
    EXPORTED: ['console.bundle.s_exported', 'success'],
    CHECK_FAILED: ['console.bundle.s_check_failed', 'error'],
    REJECTED: ['console.bundle.s_rejected', 'neutral'],
};
const INCLUDES = {
    VERSIONS: 'console.bundle.inc_versions',
    ERRORS: 'console.bundle.inc_errors',
};
const ERRORS = {
    BUNDLE_APPROVAL_REQUIRED: 'console.bundle.err_approval',
    APPROVAL_REF_INVALID: 'console.bundle.err_approval_format',
    BUNDLE_SELF_APPROVAL: 'console.bundle.err_self',
    BUNDLE_STATE: 'console.bundle.err_state',
    BUNDLE_REASON_REQUIRED: 'console.bundle.err_reason',
    BUNDLE_SAVE_FAILED: 'console.bundle.err_save',
    BUNDLE_NOT_APPROVED: 'console.bundle.err_not_approved',
    INCIDENT_NOT_FOUND: 'console.bundle.err_incident',
};

function stateBadge(state) {
    const [key, tone] = STATES[state] || STATES.AWAITING;
    return badge(t(key), tone);
}

function short(digest) {
    return digest ? digest.slice(0, 12) : '–';
}

export function startBundle() {
    const root = document.getElementById('console-screen');
    const params = new URLSearchParams(location.search);
    const incident = params.get('incident');
    const body = h('div', { id: 'console-bundle-body' });
    root.replaceChildren(body);
    let data = null;
    let latest = null;

    function problem(target, error, fallback) {
        if (error.status === 401) return;
        target.replaceChildren(banner('error', t(ERRORS[error.code] || fallback), null, { role: 'alert' }));
    }

    // ---------------------------------------------------------------- 자료 구성(⑤ ~ ⑧)
    function composition() {
        const status = h('div', { id: 'console-bundle-status', 'aria-live': 'polite' });
        const picks = Object.keys(INCLUDES).map((key) => h('input', {
            type: 'checkbox', name: 'include', value: key, checked: true, id: `console-bundle-inc-${key.toLowerCase()}`,
        }));
        const reviewed = h('input', { type: 'checkbox', id: 'console-bundle-reviewed', name: 'reviewed' });
        const approval = h('input', {
            class: 'cs-input', id: 'console-bundle-approval', name: 'approvalRef', maxlength: 64,
            placeholder: t('console.bundle.approval_placeholder'), 'aria-describedby': 'console-bundle-approval-help',
        });
        const includeState = picks.map((p) => h('span', { class: 'cs-bundle-state' }));
        const reviewState = h('span', { class: 'cs-bundle-state' });
        const approvalState = h('span', { class: 'cs-bundle-state' });
        const submit = button(t('console.bundle.create'), 'primary', 'md', { id: 'console-bundle-create' });
        const cancel = h('a', {
            class: 'cs-btn cs-btn--secondary cs-btn--md', id: 'console-bundle-cancel',
            href: page('/console/support', incident ? { ref: incident } : {}),
        }, t('console.bundle.cancel'));
        let rid = requestId();
        let busy = false;

        function sync() {
            picks.forEach((p, i) => includeState[i].replaceChildren(badge(t(p.checked ? 'console.bundle.included' : 'console.bundle.excluded'), p.checked ? 'success' : 'neutral')));
            reviewState.replaceChildren(badge(t(reviewed.checked ? 'console.bundle.checked' : 'console.bundle.unchecked'), reviewed.checked ? 'success' : 'neutral'));
            approvalState.replaceChildren(badge(t(approval.value.trim() ? 'console.bundle.entered' : 'console.bundle.unchecked'), approval.value.trim() ? 'success' : 'neutral'));
            // 승인 누락: 생성 요청 비활성
            submit.disabled = busy || !reviewed.checked || !approval.value.trim() || !picks.some((p) => p.checked);
        }
        [...picks, reviewed, approval].forEach((n) => {
            n.addEventListener('input', () => { rid = requestId(); sync(); });
            n.addEventListener('change', () => { rid = requestId(); sync(); });
        });

        submit.addEventListener('click', async () => {
            if (submit.disabled) return;
            busy = true;
            sync();
            status.replaceChildren(h('p', { class: 'cs-state' }, t('console.bundle.generating')));
            try {
                latest = await api('POST', '/support-bundles', {
                    requestId: rid, incidentRef: incident, include: picks.filter((p) => p.checked).map((p) => p.value),
                    approvalRef: approval.value, reviewed: reviewed.checked,
                });
                rid = requestId();
                toast(t(latest.state === 'CHECK_FAILED' ? 'console.bundle.discarded_toast' : 'console.bundle.created', { id: latest.bundleId }));
                await load();
            } catch (error) {
                problem(status, error, 'console.bundle.err_create');
            } finally {
                busy = false;
                sync();
            }
        });
        sync();

        const row = (label, state, control, id) => h('tr', { dataset: { row: id } },
            h('th', { scope: 'row' }, h('div', { class: 'cs-bundle-row' }, label, control)),
            h('td', {}, state));
        const parts = [
            h('h2', { class: 'cs-section-title', id: 'console-bundle-compose-title' }, t('console.bundle.compose_title')),
            h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-table--result', id: 'console-bundle-compose', 'aria-labelledby': 'console-bundle-compose-title' },
                h('thead', {}, h('tr', {},
                    h('th', { scope: 'col' }, t('console.bundle.col_item')),
                    h('th', { scope: 'col' }, t('console.bundle.col_state')))),
                h('tbody', {},
                    row(t('console.bundle.row_versions'), includeState[0], h('label', { class: 'cs-option', for: picks[0].id }, picks[0], t('console.bundle.include_label')), 'versions'),
                    row(t('console.bundle.row_errors'), includeState[1], h('label', { class: 'cs-option', for: picks[1].id }, picks[1], t('console.bundle.include_label')), 'errors'),
                    row(t('console.bundle.row_review'), reviewState, h('label', { class: 'cs-option', for: reviewed.id }, reviewed, t('console.bundle.review_label')), 'review'),
                    row(t('console.bundle.row_approval'), approvalState, h('div', {},
                        h('label', { class: 'cs-sr-only', for: approval.id }, t('console.bundle.approval_label')), approval), 'approval')))),
            h('p', { class: 'cs-help', id: 'console-bundle-approval-help' }, t('console.bundle.approval_help')),
            h('p', { class: 'cs-help' }, t('console.bundle.help')),
        ];
        // 동작 줄은 판 맨 아래(와이어). 생성 기록 다음에 둔다
        const bar = [status, h('div', { class: 'cs-bar', id: 'console-bundle-actions' }, h('div', { class: 'cs-bar__end' }, cancel, submit))];
        return { parts, bar };
    }

    // ---------------------------------------------------------------- 결과와 반출
    function decide(item, decision) {
        const status = h('div', { 'aria-live': 'polite' });
        const reason = decision === 'REJECT'
            ? h('textarea', { class: 'cs-input cs-input--area', id: 'console-bundle-reason', maxlength: 200, rows: 3, 'aria-label': t('console.bundle.reason_label') })
            : null;
        dialog({
            title: t(decision === 'APPROVE' ? 'console.bundle.approve_title' : 'console.bundle.reject_title', { id: item.bundleId }),
            body: [
                h('p', {}, t(decision === 'APPROVE' ? 'console.bundle.approve_body' : 'console.bundle.reject_body')),
                reason ? h('label', { class: 'cs-field__label', for: 'console-bundle-reason' }, t('console.bundle.reason_label')) : null,
                reason,
                status,
            ],
            actions: [
                { label: t('console.bundle.cancel'), name: 'cancel' },
                {
                    label: t(decision === 'APPROVE' ? 'console.bundle.approve' : 'console.bundle.reject'),
                    variant: decision === 'APPROVE' ? 'primary' : 'danger',
                    name: decision === 'APPROVE' ? 'approve' : 'reject',
                    onclick: async (close) => {
                        try {
                            await api('POST', `/support-bundles/${encodeURIComponent(item.bundleId)}/decision`, { decision, reason: reason ? reason.value : '' });
                            close();
                            toast(t(decision === 'APPROVE' ? 'console.bundle.approved' : 'console.bundle.rejected', { id: item.bundleId }));
                            await load();
                        } catch (error) {
                            problem(status, error, 'console.bundle.err_decide');
                        }
                    },
                },
            ],
        });
    }

    function actionsFor(item) {
        const out = [];
        if (item.state === 'AWAITING' && data.can.approve) {
            out.push(button(t('console.bundle.approve'), 'primary', 'sm', { dataset: { action: 'approve' }, onclick: () => decide(item, 'APPROVE') }));
            out.push(button(t('console.bundle.reject'), 'secondary', 'sm', { dataset: { action: 'reject' }, onclick: () => decide(item, 'REJECT') }));
        }
        if (item.state === 'EXPORTED') {
            out.push(button(t('console.bundle.download'), 'secondary', 'sm', {
                dataset: { action: 'download' },
                onclick: async () => {
                    try {
                        await downloadSealed(`/support-bundles/${encodeURIComponent(item.bundleId)}/download`);
                    } catch (error) {
                        if (error.status !== 401) toast(t(ERRORS[error.code] || 'console.bundle.err_download'));
                    }
                },
            }));
        }
        return out;
    }

    function result(item) {
        const rows = [
            ['console.bundle.r_state', stateBadge(item.state)],
            ['console.bundle.r_check', t(item.checkResult.passed ? 'console.bundle.check_passed' : 'console.bundle.check_failed')],
            ['console.bundle.r_include', item.include.map((k) => t(INCLUDES[k])).join(', ')],
            ['console.bundle.r_approval', item.approvalRef],
            ['console.bundle.r_digest', h('code', {}, short(item.digest))],
        ];
        return h('section', { class: 'cs-side-panel', id: 'console-bundle-result', dataset: { bundle: item.bundleId, state: item.state }, 'aria-labelledby': 'console-bundle-result-title' },
            h('h2', { class: 'cs-section-title', id: 'console-bundle-result-title' }, t('console.bundle.result_title', { id: item.bundleId })),
            item.state === 'CHECK_FAILED'
                ? banner('error', t('console.bundle.discarded'), null, { id: 'console-bundle-discarded', role: 'alert' })
                : item.state === 'AWAITING'
                    ? banner('warning', t('console.bundle.awaiting'), null, { id: 'console-bundle-awaiting' })
                    : null,
            h('dl', { class: 'cs-dl cs-dl--table' }, rows.map(([key, value]) => h('div', {}, h('dt', {}, t(key)), h('dd', {}, value)))),
            h('div', { class: 'cs-actions cs-actions--end' }, actionsFor(item)));
    }

    function history(items) {
        if (!items.length) return h('p', { class: 'cs-state', id: 'console-bundle-empty' }, t('console.bundle.empty'));
        return h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table', id: 'console-bundle-table', 'aria-labelledby': 'console-bundle-history-title' },
            h('thead', {}, h('tr', {},
                h('th', { scope: 'col' }, t('console.bundle.col_id')),
                h('th', { scope: 'col' }, t('console.bundle.col_incident')),
                h('th', { scope: 'col' }, t('console.bundle.col_state')),
                h('th', { scope: 'col' }, t('console.bundle.col_requested')),
                h('th', { scope: 'col' }, t('console.bundle.col_decided')),
                h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.bundle.col_actions'))))),
            h('tbody', {}, items.map((i) => h('tr', { dataset: { bundle: i.bundleId, state: i.state } },
                h('td', { class: 'cs-nowrap' }, i.bundleId),
                h('td', { class: 'cs-nowrap' }, i.incidentRef),
                h('td', {}, stateBadge(i.state), i.rejectReason ? h('p', { class: 'cs-help' }, i.rejectReason) : null),
                h('td', {}, `${i.requestedBy} · ${clock(i.requestedAt)}`),
                h('td', {}, i.decidedBy ? `${i.decidedBy} · ${clock(i.decidedAt)}` : '–'),
                h('td', {}, h('div', { class: 'cs-actions' }, actionsFor(i))))))));
    }

    function draw() {
        const target = data.incident;
        const compose = target && data.can.create ? composition() : null;
        const shown = latest && data.items.find((i) => i.bundleId === latest.bundleId);
        ready(body,
            banner('warning', t('console.bundle.banner_title'), t('console.bundle.banner'), { id: 'console-bundle-banner' }),
            tiles([
                { key: 'target', label: t('console.bundle.tile_target'), value: target ? target.ref : '–', note: t('console.bundle.tile_target_note') },
                { key: 'include', label: t('console.bundle.tile_include'), value: t('console.bundle.tile_include_value'), note: t('console.bundle.tile_include_note') },
                { key: 'export', label: t('console.bundle.tile_export'), value: t('console.bundle.tile_export_value'), note: t('console.bundle.tile_export_note') },
            ]),
            compose && compose.parts,
            !target && data.can.create ? h('p', { class: 'cs-help', id: 'console-bundle-pick' }, t('console.bundle.pick')) : null,
            shown ? result(shown) : null,
            h('h2', { class: 'cs-section-title', id: 'console-bundle-history-title' },
                t(target ? 'console.bundle.history_title' : 'console.bundle.recent_title')),
            data.awaitingCount && data.can.approve
                ? h('p', { class: 'cs-help', id: 'console-bundle-awaiting-count' }, t('console.bundle.awaiting_count', { n: data.awaitingCount }))
                : null,
            history(data.items),
            compose && compose.bar);
    }

    async function load() {
        if (!data) loading(body);
        try {
            data = await api('GET', `/support-bundles${incident ? `?incident=${encodeURIComponent(incident)}` : ''}`);
            draw();
        } catch (error) {
            if (error.status === 401) return;
            if (error.status === 403) { forbidden(body); return; }
            failed(body, t(ERRORS[error.code] || 'console.bundle.err_load'), load);
        }
    }

    load();
}
