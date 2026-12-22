import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useGlobalSearch } from './useGlobalSearch';

const ENDPOINTS = { '/api/v1/search': 'videos', '/api/v1/playlists': 'playlists', '/api/v1/users': 'members' };

function ok(body) {
	return { status: 200, body };
}

function fail(status = 500) {
	return { status, body: {} };
}

function stubSearchApi(routes) {
	const fetchMock = vi.fn((url) => {
		const { status, body } = routes[ENDPOINTS[new URL(url, 'http://localhost').pathname]];
		return Promise.resolve({ ok: status < 400, status, json: async () => body });
	});
	vi.stubGlobal('fetch', fetchMock);
	return fetchMock;
}

function requestedUrls(fetchMock) {
	return Object.fromEntries(
		fetchMock.mock.calls.map(([url]) => {
			const parsed = new URL(url, 'http://localhost');
			return [ENDPOINTS[parsed.pathname], Object.fromEntries(parsed.searchParams)];
		})
	);
}

function renderSearch(query) {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const wrapper = ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	return renderHook(({ term }) => useGlobalSearch(term), { wrapper, initialProps: { term: query } });
}

const video = (n) => ({ friendly_token: `tok${n}`, title: `Film ${n}` });

describe('useGlobalSearch', () => {
	let track;

	beforeEach(() => {
		track = vi.fn();
		window.CinemataAnalytics = { track };
	});

	afterEach(() => {
		vi.unstubAllGlobals();
		delete window.CinemataAnalytics;
	});

	it('does not search until the query has two characters', () => {
		const fetchMock = stubSearchApi({ videos: ok([]), playlists: ok([]), members: ok([]) });

		const { result } = renderSearch(' a ');

		expect(result.current.enabled).toBe(false);
		expect(result.current.isLoading).toBe(false);
		expect(result.current.isEmpty).toBe(false);
		expect(fetchMock).not.toHaveBeenCalled();
	});

	it('searches videos, playlists and members for the trimmed query, four of each', async () => {
		const fetchMock = stubSearchApi({ videos: ok([]), playlists: ok([]), members: ok([]) });

		const { result } = renderSearch('  river  ');

		await waitFor(() => expect(result.current.isLoading).toBe(false));
		expect(requestedUrls(fetchMock)).toEqual({
			videos: { q: 'river', media_type: 'video', page_size: '4' },
			playlists: { search: 'river', page_size: '4' },
			members: { search: 'river', page_size: '4' },
		});
		expect(fetchMock).toHaveBeenCalledWith(
			expect.any(String),
			expect.objectContaining({ credentials: 'same-origin' })
		);
	});

	it('shows at most four results per section and says when there are more', async () => {
		stubSearchApi({
			videos: ok({ count: 12, results: [1, 2, 3, 4, 5].map(video) }),
			playlists: ok([{ title: 'One list', url: '/playlists/1' }]),
			members: ok({
				count: 4,
				results: [{ username: 'a' }, { username: 'b' }, { username: 'c' }, { username: 'd' }],
			}),
		});

		const { result } = renderSearch('film');

		await waitFor(() => expect(result.current.isLoading).toBe(false));
		expect(result.current.videos.items.map((item) => item.title)).toEqual(['Film 1', 'Film 2', 'Film 3', 'Film 4']);
		expect(result.current.videos.hasMore).toBe(true);
		expect(result.current.playlists).toMatchObject({ items: [{ title: 'One list' }], hasMore: false });
		expect(result.current.members.hasMore).toBe(false);
		expect(result.current.isEmpty).toBe(false);
	});

	it('treats an unexpected payload as no results', async () => {
		stubSearchApi({ videos: ok({ detail: 'odd' }), playlists: ok(null), members: ok({ results: [] }) });

		const { result } = renderSearch('film');

		await waitFor(() => expect(result.current.isEmpty).toBe(true));
		expect(result.current.videos.items).toEqual([]);
	});

	it('reports an empty search once to analytics', async () => {
		stubSearchApi({ videos: ok([]), playlists: ok([]), members: ok([]) });

		const { result, rerender } = renderSearch('zzzz');

		await waitFor(() => expect(result.current.isEmpty).toBe(true));
		rerender({ term: 'zzzz ' });
		await waitFor(() => expect(track).toHaveBeenCalledTimes(1));
		expect(track).toHaveBeenCalledWith('search_no_results');
	});

	it('does not report a search that found something', async () => {
		stubSearchApi({ videos: ok([video(1)]), playlists: ok([]), members: ok([]) });

		const { result } = renderSearch('film');

		await waitFor(() => expect(result.current.videos.items).toHaveLength(1));
		expect(track).not.toHaveBeenCalled();
	});

	it('keeps the other sections when one section fails', async () => {
		stubSearchApi({ videos: ok([video(1)]), playlists: fail(), members: ok([]) });

		const { result } = renderSearch('film');

		await waitFor(() => expect(result.current.playlists.isError).toBe(true));
		expect(result.current.isError).toBe(false);
		expect(result.current.isEmpty).toBe(false);
		expect(result.current.videos.items).toHaveLength(1);
	});

	it('fails as a whole only when every section fails', async () => {
		stubSearchApi({ videos: fail(502), playlists: fail(), members: fail(403) });

		const { result } = renderSearch('film');

		await waitFor(() => expect(result.current.isError).toBe(true));
		expect(result.current.isEmpty).toBe(false);
		expect(track).not.toHaveBeenCalled();
	});
});
