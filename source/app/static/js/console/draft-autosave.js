/**
 * ADM 00.03 ⑥ 작성 중인 설정 초안 자동 저장(K-16).
 *
 * 설정 초안 편집 화면이 `autosave` 로 등록하면, 바뀐 값이 있을 때 30초 간격으로 서버에
 * 설정 초안을 저장하고 자동 로그아웃 경고가 뜰 때 바로 저장한다(`flushDraft`). 저장은
 * 화면의 [설정 초안 저장]과 같은 API 를 쓰므로 다시 로그인하면 이어서 고친다. 입력 중인
 * 칸이 있으면 화면을 다시 그리지 않아 입력이 끊기지 않는다.
 */

export const AUTOSAVE_MS = 30000;

let entry = null;
let timer = 0;
let running = null;

/**
 * @param {{dirty: () => boolean, ready?: () => boolean, save: () => Promise<void>}} editor
 *   dirty: 저장하지 않은 값이 있는지, ready: 지금 저장해도 되는지(화면 오류 · 권한),
 *   save: 자동 저장(화면을 떠나지 않는다)
 */
export function autosave(editor) {
    entry = { ready: () => true, ...editor };
    clearInterval(timer);
    timer = setInterval(() => { flushDraft(); }, AUTOSAVE_MS);
}

/** 바뀐 값이 있으면 지금 저장한다. 이미 저장 중이면 그 저장을 기다린다 */
export async function flushDraft() {
    if (running) return running;
    const current = entry;
    if (!current || !current.dirty() || !current.ready()) return undefined;
    running = (async () => {
        try {
            await current.save();
        } catch {
            // 화면이 오류 문구를 보인다. 다음 간격에 다시 저장한다
        } finally {
            running = null;
        }
    })();
    return running;
}

/** 입력 중인 칸이 이 영역 안에 있는지. 있으면 자동 저장 뒤 화면을 다시 그리지 않는다 */
export function typing(root) {
    const active = document.activeElement;
    return Boolean(active && root.contains(active) && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName));
}

/** 자동 저장 뒤 화면 갱신: 입력 중이면 [설정 초안 저장] 버튼 상태만 맞춘다 */
export function settle(root, render, dirty) {
    if (!typing(root)) {
        render();
        return;
    }
    const save = root.querySelector('[data-action="save"]');
    if (save) save.disabled = !dirty();
}
