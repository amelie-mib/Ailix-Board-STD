/**
 * 01.03 이동 전 미저장 확인(목록 이동 01.03, 로그아웃 01.03-L, 화면 전환 02.04 SCR-CFG-013),
 * 06.04a 검토 초안에서 다른 화면으로 이동(사이드바 · 경로 줄 · 목록 · 로그아웃).
 * 편집 화면(06.03, 06.03a)이 registerEditor 로 미저장 여부와 저장 함수를 알린다.
 * 저장 성공 뒤에만 요청한 이탈을 실행하고, 버리기는 명시 선택일 때만 한다.
 */

import { t } from '../i18n.js';
import { button, metaText, notice, openDialog, setBusy, h } from './ui.js';

let editor = null;

/**
 * registerEditor({ dirty: () => boolean, save: () => Promise<{ ok, conflict?, expired?, forbidden? }>,
 *   discard?: (kind) => void, savedLabel?: () => string })
 * savedLabel 을 주면 확인 창에 '이동하려는 곳 | 마지막 저장' 줄을 넣는다(06.04a).
 * 돌려주는 함수를 부르면 등록을 푼다.
 */
export function registerEditor(value) {
    editor = value;
    return () => { if (editor === value) editor = null; };
}

export function hasUnsaved() {
    try { return Boolean(editor && editor.dirty()); } catch { return false; }
}

/** 미저장 수정이 있는 동안 탭 닫기는 브라우저 기본 확인창만(문구 지정 불가) */
addEventListener('beforeunload', (event) => {
    if (hasUnsaved()) { event.preventDefault(); event.returnValue = ''; }
});

const KINDS = {
    list: { text: 'clinician.leave.list_text', save: 'clinician.action.save_and_move', discard: 'clinician.action.move_without_saving', dest: 'clinician.leave.dest_list' },
    logout: { text: 'clinician.leave.logout_text', save: 'clinician.action.save_and_logout', discard: 'clinician.action.logout_without_saving', dest: 'clinician.leave.dest_logout' },
    move: { text: 'clinician.leave.move_text', save: 'clinician.action.save_and_move', discard: 'clinician.action.move_without_saving', failed: 'clinician.leave.move_failed' },
};

/**
 * confirmLeave(kind, go, { dest, onExpired, onConflict, onForbidden }): 미저장이 없으면 바로 go().
 * kind: 'list'(01.03) · 'logout'(01.03-L) · 'move'(06.04a, dest = 이동하려는 곳 이름).
 * 목적지는 요청할 때 고정된다.
 */
export function confirmLeave(kind, go, handlers = {}) {
    if (!hasUnsaved()) { go(); return; }
    const words = KINDS[kind];
    if (!words) throw new TypeError(`confirmLeave: ${kind}`);
    const message = h('div', {});
    const where = handlers.dest || (words.dest ? t(words.dest) : '');
    const saved = editor.savedLabel ? editor.savedLabel() : '';
    const line = saved && where ? metaText({ as: 'p', size: 14, children: t('clinician.leave.where', { dest: where, at: saved }) }) : null;
    // 06.04a: 검토 초안(저장 시각이 있는 편집 화면)은 머리 메뉴로 나가든 경로 줄로 나가든 같은 문구를 쓴다
    const review = Boolean(editor.savedLabel) && kind !== 'logout';
    const body = h('div', { class: review ? 'cl-approve' : undefined }, h('p', {}, t(review ? KINDS.move.text : words.text)), line, message);
    const keep = button({ variant: 'secondary', size: 'sm', label: t('clinician.action.keep_editing') });
    const save = button({ variant: 'primary', size: 'sm', label: t(words.save) });
    const discard = button({ variant: 'secondary', size: 'sm', label: t(words.discard) });
    const dialog = openDialog({ width: 560, title: t('clinician.leave.title'), body, cancel: keep, primary: save, discard });
    const lock = (busy) => {
        for (const node of [keep, save, discard]) node.disabled = busy;
        setBusy(save, busy);
    };
    save.addEventListener('click', async () => {
        lock(true);
        let result;
        try { result = await editor.save(); } catch { result = { ok: false }; }
        lock(false);
        if (result && result.ok) { dialog.close(); go(); return; }
        if (result && result.expired) { dialog.close(); handlers.onExpired?.(); return; }
        if (result && result.forbidden) { dialog.close(); handlers.onForbidden?.(); return; }
        if (result && result.conflict) { dialog.close(); handlers.onConflict?.(); return; }
        // 저장 실패: 이탈을 취소하고 화면에 머문다. 수정 내용은 그대로
        message.replaceChildren(notice({ tone: 'error', urgent: true, children: t((review && KINDS.move.failed) || words.failed || 'clinician.leave.save_failed') }));
        save.focus();
    });
    discard.addEventListener('click', () => {
        dialog.close();
        try { editor.discard?.(kind); } catch { /* 폐기는 화면이 다시 그린다 */ }
        go();
    });
}

/** 저장한 뒤에만 go(). 02.04 [초안 저장 후 이동]: 저장 실패 시 이동 안 함. 결과를 돌려준다 */
export async function saveThen(go) {
    if (!hasUnsaved()) { go(); return { ok: true }; }
    let result;
    try { result = await editor.save(); } catch { result = { ok: false }; }
    if (result && result.ok) go();
    return result || { ok: false };
}

/** 저장 충돌 문구(06.04 로 넘어가기 전 안내) */
export function conflictNotice() {
    return notice({ tone: 'warning', children: t('clinician.leave.conflict') });
}
