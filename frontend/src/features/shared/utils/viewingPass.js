function readCsrfCookie() {
	if (typeof document === 'undefined' || !document.cookie) {
		return null;
	}
	const cookies = document.cookie.split(';');
	for (const rawCookie of cookies) {
		const cookie = rawCookie.trim();
		if (cookie.startsWith('csrftoken=')) {
			return decodeURIComponent(cookie.slice('csrftoken='.length));
		}
	}
	return null;
}

function isHlsUrl(url) {
	if (typeof url !== 'string' || !url.trim()) {
		return false;
	}
	const pathPart = url.split(/[?#]/, 1)[0].toLowerCase();
	return pathPart.includes('/media/hls/') || pathPart.endsWith('.m3u8');
}

export function hasHlsInfo(hlsInfo) {
	if (!hlsInfo || typeof hlsInfo !== 'object') {
		return false;
	}
	return Object.values(hlsInfo).some((url) => typeof url === 'string' && url.trim() !== '');
}

export function appendViewingPass(url, viewingPass) {
	if (!viewingPass || !isHlsUrl(url)) {
		return url;
	}
	const isAbsolute = /^[a-z][a-z\d+.-]*:\/\//i.test(url);
	try {
		const base = globalThis.location?.origin || 'http://localhost';
		const parsed = new URL(url, base);
		parsed.searchParams.set('pass', viewingPass);
		return isAbsolute ? parsed.toString() : `${parsed.pathname}${parsed.search}${parsed.hash}`;
	} catch {
		const separator = url.includes('?') ? '&' : '?';
		return `${url}${separator}pass=${encodeURIComponent(viewingPass)}`;
	}
}

export function applyViewingPassToHlsInfo(hlsInfo, viewingPass) {
	if (!hlsInfo || typeof hlsInfo !== 'object' || !viewingPass) {
		return hlsInfo;
	}
	const rewritten = {};
	for (const [key, url] of Object.entries(hlsInfo)) {
		rewritten[key] = typeof url === 'string' && url.trim() !== '' ? appendViewingPass(url, viewingPass) : url;
	}
	return rewritten;
}

export async function requestViewingPass(friendlyToken, { accessToken = null, signal } = {}) {
	let url = `/api/v1/media/${encodeURIComponent(friendlyToken)}/viewing-pass`;
	if (accessToken && String(accessToken).trim() !== '') {
		url += `?token=${encodeURIComponent(accessToken)}`;
	}

	const headers = { 'Content-Type': 'application/json' };
	const csrfToken = readCsrfCookie();
	if (csrfToken) {
		headers['X-CSRFToken'] = csrfToken;
	}

	const response = await fetch(url, {
		method: 'POST',
		credentials: 'same-origin',
		headers,
		signal,
	});

	if (!response.ok) {
		throw new Error(`Failed to obtain viewing pass: ${response.status}`);
	}

	const data = await response.json();
	if (!data?.pass) {
		throw new Error('Viewing pass response missing pass token');
	}

	return {
		pass: data.pass,
		viewingCode: data.viewing_code ?? null,
		expiresIn: data.expires_in ?? null,
	};
}
