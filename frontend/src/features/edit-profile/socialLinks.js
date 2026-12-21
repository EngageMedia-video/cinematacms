// Previews how each social link will show, with the platform rules the server sends.
// The server checks the links again on save (users/social_links.py), so its answer wins.

const SCHEME = /^[a-z][a-z0-9+.-]*:/i;
// "festival.example.org:8443/programme" also matches SCHEME, but the part after ":" is a port.
const HOST_AND_PORT = /^[a-z0-9.-]+:[0-9]+(?:[/?#]|$)/i;
const FULL_LINK = 'Enter a full link, such as https://instagram.com/your-name';
// The rows are saved as one comma-separated value, so a comma inside a link would split it in two.
const COMMA = 'Remove the comma. Commas separate links, so put each link in its own row.';

function platformFor(host, platforms) {
	return platforms.find((platform) =>
		platform.hosts.some((domain) => host === domain || host.endsWith(`.${domain}`))
	);
}

// A platform reads "%73tatus" as "status". A segment whose escapes do not decode is kept as typed, as the server does.
function decoded(segment) {
	try {
		return decodeURIComponent(segment);
	} catch {
		return segment;
	}
}

// "" means the platform's home page; null means a post or another page.
function handleFor(platform, url) {
	const segments = url.pathname.split('/').filter(Boolean);
	if (!segments.length) return '';
	const first = segments[0].toLowerCase();
	if (platform.id_page && first === platform.id_page) {
		const id = url.searchParams.get('id') || '';
		return /^\d+$/.test(id) ? id : null;
	}
	if (platform.handle_prefixes.includes(first)) return segments[1] || '';
	if (platform.prefix_required || platform.not_profiles.includes(first)) return null;
	if (platform.numeric_posts && /^\d+$/.test(first)) return null;
	if (segments.length > 1 && platform.post_segments.includes(decoded(segments[1]).toLowerCase())) return null;
	if (platform.at_handles) return segments[0].startsWith('@') && segments[0].length > 1 ? segments[0].slice(1) : null;
	return segments[0].replace(/^@/, '') || null;
}

function checkSocialLink(text, platforms) {
	const trimmed = (text || '').trim();
	if (!trimmed) return { empty: true };
	if (trimmed.includes(',')) return { error: COMMA };
	const withScheme = HOST_AND_PORT.test(trimmed) || !SCHEME.test(trimmed) ? `https://${trimmed}` : trimmed;
	// The profile opens every link over https. Switching before parsing keeps an explicit ":80", as the server does.
	const httpsText = withScheme.replace(/^http:/i, 'https:');
	// Browsers read "\" as "/", so the server refuses a backslash.
	if (httpsText.includes('\\')) return { error: FULL_LINK };
	let url;
	try {
		url = new URL(httpsText);
	} catch {
		return { error: FULL_LINK };
	}
	if (url.protocol !== 'https:') return { error: 'Use a link that starts with https://' };
	if (!url.hostname) return { error: FULL_LINK };
	if (url.username || url.password) return { error: 'Remove the sign-in details from this link.' };
	const host = url.hostname.toLowerCase();
	const platform = platformFor(host, platforms);
	if (!platform) {
		const port = url.port && url.port !== '443' ? `:${url.port}` : '';
		const site = (host.replace(/^www\./, '') + port + url.pathname + url.search).replace(/\/$/, '');
		// The host is already lowercase. The path and query keep their case: bit.ly/AbC and bit.ly/abc differ.
		return { site, key: `url:${site}` };
	}
	const handle = handleFor(platform, url);
	if (handle === '')
		return { platform, error: `Link to your ${platform.name} profile, not the ${platform.name} home page.` };
	if (handle === null)
		return { platform, error: `Link to your ${platform.name} profile, not a post or page on ${platform.name}.` };
	return { platform, handle, key: `${platform.id}:${handle.toLowerCase()}` };
}

export function checkSocialLinks(links, platforms) {
	const seen = new Set();
	return links.map((text) => {
		const result = checkSocialLink(text, platforms);
		if (!result.key) return result;
		if (seen.has(result.key)) {
			const error = result.platform
				? `You already added this ${result.platform.name} profile.`
				: 'You already added this link.';
			return { platform: result.platform, error };
		}
		seen.add(result.key);
		return result;
	});
}

export function describeSocialLink(result) {
	return result.platform ? `${result.platform.name} · shows as @${result.handle}` : `Shows as ${result.site}`;
}
