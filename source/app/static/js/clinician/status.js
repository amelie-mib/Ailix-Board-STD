/**
 * 상태 사전(00.08). 원본은 app/services/clinician/status.py — 서버가 #cl-status 로 심어 준다.
 * 화면은 상태 이름과 톤을 직접 정하지 않고 여기서 읽는다(같은 이름 = 같은 톤, 금지 17).
 */

import { t } from '../i18n.js';
import { statusBadge, metaText } from './ui.js';

function readTable() {
    const element = document.getElementById('cl-status');
    if (!element) return {};
    try {
        return JSON.parse(element.textContent);
    } catch {
        return {};
    }
}

export const STATUS = Object.freeze(readTable());

export function label(code, params) {
    const entry = STATUS[code];
    if (!entry) throw new TypeError(`status: ${code}`);
    return t(entry.label, params);
}

/**
 * 상태 표시. 배지 상태는 StatusBadge, 보조 문구 상태는 MetaText.
 * 톤이 아직 정해지지 않은 상태(미정)는 그리지 않고 오류를 던진다 — 와이어 톤을 확인한 뒤 status.py 에 채운다.
 */
export function statusView(code, params) {
    const entry = STATUS[code];
    if (!entry) throw new TypeError(`status: ${code}`);
    const text = t(entry.label, params);
    if (entry.kind === 'meta') return metaText({ children: text });
    // 00.08 톤 '–'(새 접수 제한 · 비밀번호 변경 필요)는 배지가 아니라 화면 배너로 그린다
    if (entry.kind === 'banner') throw new TypeError(`status is a banner: ${code}`);
    if (!entry.tone) throw new TypeError(`status tone undecided: ${code}`);
    return statusBadge({ tone: entry.tone, children: text });
}
