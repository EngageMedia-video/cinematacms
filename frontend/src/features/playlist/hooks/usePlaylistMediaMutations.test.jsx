import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useRemovePlaylistMediaMutation, useReorderPlaylistMediaMutation } from './usePlaylistMediaMutations';
import { playlistQueryKey } from './usePlaylistQuery';

const config = { api: { playlists: '/api/v1/playlists' } };
const trailer = (id) => ({ playlist_media_id: id, friendly_token: 'trailer' });
const filmA = { playlist_media_id: 2, friendly_token: 'film-a' };
const filmB = { playlist_media_id: 3, friendly_token: 'film-b' };
// The issue's screening playlist: the same trailer opens and closes the program.
const screening = [trailer(1), filmA, filmB, trailer(4)];

afterEach(() => {
	vi.unstubAllGlobals();
});

function renderMutation(useMutationHook, playlistMedia) {
	const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
	client.setQueryData(playlistQueryKey('list-token'), { playlist_media: playlistMedia });
	const fetch = vi.fn(async () => ({ ok: true, status: 201 }));
	vi.stubGlobal('fetch', fetch);
	const wrapper = ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	const { result } = renderHook(() => useMutationHook('list-token', config), { wrapper });
	const sentBodies = () => fetch.mock.calls.map(([, init]) => JSON.parse(init.body));
	const listed = () => client.getQueryData(playlistQueryKey('list-token')).playlist_media;
	return { result, sentBodies, listed };
}

describe('removing a film listed twice', () => {
	it.each([
		{ removed: 3, sent: 4, remaining: [trailer(1), filmA, filmB] },
		{ removed: 0, sent: 1, remaining: [filmA, filmB, trailer(4)] },
	])('removes only the chosen copy (entry $sent)', async ({ removed, sent, remaining }) => {
		const { result, sentBodies, listed } = renderMutation(useRemovePlaylistMediaMutation, screening);

		act(() => result.current.mutate({ entry: screening[removed] }));

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(sentBodies()).toEqual([{ type: 'remove', media_friendly_token: 'trailer', playlist_media_id: sent }]);
		expect(listed()).toEqual(remaining);
	});

	it('removes every copy when the cached playlist predates entry ids', async () => {
		const legacy = screening.map(({ friendly_token }) => ({ friendly_token }));
		const { result, sentBodies, listed } = renderMutation(useRemovePlaylistMediaMutation, legacy);

		act(() => result.current.mutate({ entry: legacy[3] }));

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(sentBodies()).toEqual([{ type: 'remove', media_friendly_token: 'trailer' }]);
		expect(listed()).toEqual([{ friendly_token: 'film-a' }, { friendly_token: 'film-b' }]);
	});
});

describe('reordering a film listed twice', () => {
	it('moves the last copy up one spot by its own entry', async () => {
		const { result, sentBodies } = renderMutation(useReorderPlaylistMediaMutation, screening);

		act(() => result.current.mutate({ media: [trailer(1), filmA, trailer(4), filmB], previousMedia: screening }));

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(sentBodies()).toEqual([
			{ type: 'ordering', media_friendly_token: 'trailer', playlist_media_id: 4, ordering: 3 },
			{ type: 'ordering', media_friendly_token: 'film-b', playlist_media_id: 3, ordering: 4 },
		]);
	});

	it('sends both rows when two copies of one film swap places', async () => {
		const pair = [trailer(1), trailer(2)];
		const { result, sentBodies } = renderMutation(useReorderPlaylistMediaMutation, pair);

		act(() => result.current.mutate({ media: [trailer(2), trailer(1)], previousMedia: pair }));

		await waitFor(() => expect(result.current.isSuccess).toBe(true));
		expect(sentBodies()).toEqual([
			{ type: 'ordering', media_friendly_token: 'trailer', playlist_media_id: 2, ordering: 1 },
			{ type: 'ordering', media_friendly_token: 'trailer', playlist_media_id: 1, ordering: 2 },
		]);
	});
});
