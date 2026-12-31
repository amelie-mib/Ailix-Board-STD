/**
 * 2인 승인의 승인 보기(ADM 02.04 · 03.05a ⑥-2 · 03.08a · 07.02)
 *
 * 다른 정책관리자에게는 요청 내용과 [반려] [승인]을, 요청한 본인에게는 '승인 대기'와 [요청 취소]를
 * 보인다. 처리한 뒤에는 화면이 서버 상태를 다시 읽는다.
 */

import { t } from '../i18n.js';
import { executeDialog } from './execute.js';
import { api, requestId } from './http.js';
import { banner, button, dialog, h, toast } from './ui.js';

function stamp(iso) {
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

const RETURNED = {
    REJECTED: 'console.approval.rejected',
    EXPIRED: 'console.approval.expired',
    INVALID: 'console.approval.invalid',
};

/** 기다리는 승인 요청: 본인은 '승인 대기', 승인자는 누가 왜 요청했는지 */
export function approvalBanner(asked) {
    const body = asked.mine
        ? t('console.approval.mine_body', { at: stamp(asked.at), expires: stamp(asked.expiresAt) })
        : t('console.approval.other_body', { reason: asked.reason, at: stamp(asked.at), expires: stamp(asked.expiresAt) });
    return banner('info', asked.mine ? t('console.approval.mine') : t('console.approval.other', { name: asked.name }), body, { id: 'console-approval' });
}

/** 내가 보낸 요청이 반려 · 만료 · 무효로 끝났을 때 */
export function returnedBanner(result) {
    if (!result) return null;
    return banner('warning', t(RETURNED[result.state]),
        result.state === 'REJECTED' ? t('console.approval.rejected_body', { name: result.name || '–', reason: result.reason || '–' }) : t('console.approval.again'),
        { id: 'console-approval-returned' });
}

/** 이미 처리됐거나 만료 · 무효인 요청의 안내 */
function errorText(error) {
    if (error.code === 'APPROVAL_CLOSED') return t(RETURNED[error.details?.state] || 'console.approval.closed');
    if (error.code === 'TWO_PERSON_MANAGERS') return t('console.session.err_two_person_managers');
    return t('console.approval.err');
}

/**
 * 아래 동작 줄의 버튼. 승인자는 [반려] [승인], 본인은 [요청 취소]
 * @param {{id: string, mine: boolean}} asked
 * @param {{body: string, can?: boolean, done: (result: {jobId: string|null}, action: string) => unknown, reload: () => unknown}} options
 *   body: [승인] 대화상자에서 승인하면 무엇이 되는지. done: 처리한 뒤. reload: 상태가 바뀌어 다시 읽을 때
 */
export function approvalActions(asked, { body, can = true, done, reload }) {
    const send = (action, value) => api('POST', `/approvals/${encodeURIComponent(asked.id)}/${action}`, value);
    const fail = async (error) => {
        if (error.status === 401) return;
        toast(errorText(error));
        await reload();
    };
    if (asked.mine) {
        const once = requestId();
        return [button(t('console.approval.cancel'), 'secondary', 'md', {
            'data-action': 'approval-cancel',
            onclick: async (event) => {
                event.currentTarget.disabled = true;
                try {
                    const result = await send('cancel', { requestId: once });
                    toast(t('console.approval.cancelled'));
                    await done(result, 'cancel');
                } catch (error) { await fail(error); }
            },
        })];
    }
    if (!can) return [];
    return [
        button(t('console.approval.reject'), 'secondary', 'md', { 'data-action': 'approval-reject', onclick: () => rejectDialog(send, done, fail) }),
        button(t('console.approval.approve'), 'primary', 'md', {
            'data-action': 'approval-approve',
            onclick: () => {
                const once = requestId();
                executeDialog({
                    title: t('console.approval.approve'),
                    body: [h('p', {}, body)],
                    confirm: t('console.approval.approve'),
                    withReason: false,
                    send: async ({ password }) => {
                        const result = await send('approve', { password, requestId: once });
                        toast(t('console.approval.approved'));
                        await done(result, 'approve');
                    },
                    fail,
                });
            },
        }),
    ];
}

function rejectDialog(send, done, fail) {
    const once = requestId();
    let go = null;
    const reason = h('input', { class: 'cs-input', id: 'console-approval-reason', maxlength: 500, autocomplete: 'off', required: true });
    reason.addEventListener('input', () => { go.disabled = !reason.value.trim(); });
    dialog({
        title: t('console.approval.reject'),
        body: [h('label', { class: 'cs-field', for: 'console-approval-reason' },
            h('span', { class: 'cs-field__label' }, t('console.approval.reject_reason')), reason,
            h('span', { class: 'cs-help' }, t('console.approval.reject_help')))],
        actions: [
            { label: t('console.common.cancel'), variant: 'secondary', onclick: (close) => close() },
            {
                label: t('console.approval.reject'), variant: 'primary', name: 'approval-reject-confirm', disabled: true, ref: (node) => { go = node; },
                onclick: async (close) => {
                    go.disabled = true;
                    try {
                        const result = await send('reject', { reason: reason.value.trim(), requestId: once });
                        close();
                        toast(t('console.approval.reject_done'));
                        await done(result, 'reject');
                    } catch (error) {
                        close();
                        await fail(error);
                    }
                },
            },
        ],
    });
}
