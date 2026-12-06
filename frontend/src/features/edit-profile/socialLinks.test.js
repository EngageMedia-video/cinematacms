import { describe, expect, it } from 'vitest';
import { checkSocialLinks, describeSocialLink } from './socialLinks';

// The same platform rules the server sends in the page config (users/social_links.py).
const PLATFORMS = [
	{
		id: 'instagram',
		name: 'Instagram',
		hosts: ['instagram.com'],
		handle_prefixes: [],
		prefix_required: false,
		at_handles: false,
		not_profiles: ['p', 'reel'],
		numeric_posts: false,
		id_page: null,
		post_segments: [],
	},
	{
		id: 'facebook',
		name: 'Facebook',
		hosts: ['facebook.com', 'fb.com'],
		handle_prefixes: [],
		prefix_required: false,
		at_handles: false,
		not_profiles: ['watch'],
		numeric_posts: false,
		id_page: 'profile.php',
		post_segments: [],
	},
	{
		id: 'youtube',
		name: 'YouTube',
		hosts: ['youtube.com'],
		handle_prefixes: ['c', 'channel', 'user'],
		prefix_required: false,
		at_handles: false,
		not_profiles: ['watch'],
		numeric_posts: false,
		id_page: null,
		post_segments: [],
	},
	{
		id: 'vimeo',
		name: 'Vimeo',
		hosts: ['vimeo.com'],
		handle_prefixes: [],
		prefix_required: false,
		at_handles: false,
		not_profiles: [],
		numeric_posts: true,
		id_page: null,
		post_segments: [],
	},
	{
		id: 'tiktok',
		name: 'TikTok',
		hosts: ['tiktok.com'],
		handle_prefixes: [],
		prefix_required: false,
		at_handles: true,
		not_profiles: [],
		numeric_posts: false,
		id_page: null,
		post_segments: ['video', 'photo'],
	},
	{
		id: 'linkedin',
		name: 'LinkedIn',
		hosts: ['linkedin.com'],
		handle_prefixes: ['in', 'company'],
		prefix_required: true,
		at_handles: false,
		not_profiles: [],
		numeric_posts: false,
		id_page: null,
		post_segments: [],
	},
];

function check(...links) {
	return checkSocialLinks(links, PLATFORMS);
}

describe('checkSocialLinks', () => {
	it('shows a platform profile as its @handle', () => {
		const [instagram, youtube, facebook] = check(
			'https://www.instagram.com/rivers.sample/',
			'youtube.com/channel/UCabc123',
			'https://www.facebook.com/profile.php?id=100012345'
		);

		expect(describeSocialLink(instagram)).toBe('Instagram · shows as @rivers.sample');
		expect(describeSocialLink(youtube)).toBe('YouTube · shows as @UCabc123');
		expect(describeSocialLink(facebook)).toBe('Facebook · shows as @100012345');
	});

	it('shows any other link as its address, with the port', () => {
		const [site, withPort] = check(
			'https://www.festival.example.org/programme/',
			'festival.example.org:8443/programme'
		);

		expect(describeSocialLink(site)).toBe('Shows as festival.example.org/programme');
		expect(describeSocialLink(withPort)).toBe('Shows as festival.example.org:8443/programme');
	});

	it('gives the reason a link cannot be saved, in the words the server uses', () => {
		const results = check(
			'javascript:alert(1)',
			'https://name@evil.example/',
			'https://www.instagram.com/',
			'https://www.youtube.com/watch?v=abc',
			'https://vimeo.com/123456',
			'https://www.tiktok.com/tag/film',
			'https://www.tiktok.com/@rivers/video/7234567890123456789',
			'https://www.tiktok.com/@rivers/%76ideo/7234567890123456789',
			'https://www.linkedin.com/feed/',
			'https://evil.example\\@www.instagram.com/x'
		);

		expect(results.map((result) => result.error)).toEqual([
			'Use a link that starts with https://',
			'Remove the sign-in details from this link.',
			'Link to your Instagram profile, not the Instagram home page.',
			'Link to your YouTube profile, not a post or page on YouTube.',
			'Link to your Vimeo profile, not a post or page on Vimeo.',
			'Link to your TikTok profile, not a post or page on TikTok.',
			'Link to your TikTok profile, not a post or page on TikTok.',
			'Link to your TikTok profile, not a post or page on TikTok.',
			'Link to your LinkedIn profile, not a post or page on LinkedIn.',
			'Enter a full link, such as https://instagram.com/your-name',
		]);
	});

	it('marks the second copy of a profile or address as a duplicate', () => {
		const results = check(
			'https://www.instagram.com/rivers',
			'instagram.com/Rivers/',
			'https://festival.example.org/a',
			'https://www.festival.example.org/a/',
			'https://festival.example.org:8443/a'
		);

		expect(results.map((result) => result.error ?? null)).toEqual([
			null,
			'You already added this Instagram profile.',
			null,
			'You already added this link.',
			null,
		]);
	});

	it('keeps the case of a path, so short links that differ only by case are different links', () => {
		const results = check('https://bit.ly/AbC', 'https://bit.ly/abc', 'https://Bit.ly/abc');

		expect(results.map((result) => result.error ?? null)).toEqual([null, null, 'You already added this link.']);
	});

	it('keeps a path segment whose escapes do not decode as it was typed', () => {
		const [result] = check('https://www.tiktok.com/@rivers/%E0%A4%A');

		expect(result.error).toBeUndefined();
		expect(describeSocialLink(result)).toBe('TikTok · shows as @rivers');
	});

	it('moves an http link to https without losing an explicit port', () => {
		const results = check(
			'http://festival.example.org:80/a',
			'https://festival.example.org/a',
			'http://festival.example.org:443/b',
			'https://festival.example.org/b'
		);

		expect(describeSocialLink(results[0])).toBe('Shows as festival.example.org:80/a');
		expect(results.map((result) => result.error ?? null)).toEqual([
			null,
			null,
			null,
			'You already added this link.',
		]);
	});

	it('refuses a comma, which separates links in the saved value', () => {
		expect(check('https://festival.example.org/programme?days=1,2')[0].error).toBe(
			'Remove the comma. Commas separate links, so put each link in its own row.'
		);
	});

	it('treats an empty row as empty, not as an error', () => {
		expect(check('   ')[0]).toEqual({ empty: true });
	});
});
