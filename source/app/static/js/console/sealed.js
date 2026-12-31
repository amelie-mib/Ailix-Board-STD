/**
 * 암호 ZIP 내려받기 (ADM 06.02a ⑧ 감사 파일, 08.02 ⑧-1 장애 분석 자료)
 *
 * 서버는 누를 때마다 새 비밀번호로 AES-256 암호 ZIP 을 만들어 파일(base64), 비밀번호,
 * 확인값(SHA-256)을 응답 본문에 한 번 싣는다. 비밀번호는 이 창에만 보이고 저장하지 않는다.
 */

import { t } from '../i18n.js';
import { api } from './http.js';
import { banner, dialog, h } from './ui.js';

function save(file) {
    const raw = atob(file.content);
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
    const url = URL.createObjectURL(new Blob([bytes], { type: file.mediaType || 'application/zip' }));
    const link = h('a', { href: url, download: file.fileName, hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function show(file) {
    dialog({
        title: t('console.sealed.title'),
        dismissible: false,
        body: [
            banner('warning', t('console.sealed.once'), null),
            h('dl', { class: 'cs-dl cs-dl--table', id: 'console-sealed-file' },
                h('div', {}, h('dt', {}, t('console.sealed.file')), h('dd', {}, file.fileName)),
                h('div', {}, h('dt', {}, t('console.sealed.password')), h('dd', {}, h('code', { id: 'console-sealed-password', class: 'cs-secret' }, file.password))),
                h('div', {}, h('dt', {}, t('console.sealed.sha256')), h('dd', {}, h('code', { id: 'console-sealed-sha256', class: 'cs-secret' }, file.sha256)))),
            h('p', { class: 'cs-help', id: 'console-sealed-help' }, t('console.sealed.open_with')),
        ],
        actions: [{ label: t('console.sealed.close'), variant: 'primary', name: 'close' }],
    });
}

/** path 로 암호 ZIP 을 받아 저장하고 비밀번호 창을 띄운다. 실패는 ApiError 로 던진다 */
export async function downloadSealed(path, body = {}) {
    const file = await api('POST', path, body);
    save(file);
    show(file);
}
