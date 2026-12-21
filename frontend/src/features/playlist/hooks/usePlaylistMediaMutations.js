import { useCallback } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { apiFetch } from '../../shared/utils/api';
import { getPlaylistApiUrl, moveItem, playlistEntryKey } from '../utils/playlist';
import { playlistQueryKey } from './usePlaylistQuery';

function entryFields(item) {
	return item.playlist_media_id == null
		? { media_friendly_token: item.friendly_token }
		: { media_friendly_token: item.friendly_token, playlist_media_id: item.playlist_media_id };
}

// Follow-up: the API only supports per-item `PUT type=ordering`, so a
// long-distance move still costs one sequential request per shifted row and is
// not atomic server-side (matches legacy behavior; the onSettled refetch
// reconciles the UI). A batch endpoint that accepts the full ordered token
// list in one transaction would fix both.
async function updateMediaOrder(config, token, media, previousMedia) {
	const playlistUrl = getPlaylistApiUrl(config, token);

	for (let index = 0; index < media.length; index += 1) {
		const item = media[index];
		if (playlistEntryKey(previousMedia?.[index]) === playlistEntryKey(item)) {
			continue;
		}
		const response = await apiFetch(playlistUrl, {
			method: 'PUT',
			body: {
				type: 'ordering',
				...entryFields(item),
				ordering: index + 1,
			},
		});

		if (!response.ok) {
			throw new Error(`Failed to reorder playlist media: ${response.status}`);
		}
	}
}

export function useReorderPlaylistMediaMutation(token, config) {
	const queryClient = useQueryClient();

	return useMutation({
		mutationFn: async ({ media, previousMedia }) => {
			await updateMediaOrder(config, token, media, previousMedia);
			return media;
		},
		onMutate: async ({ media }) => {
			await queryClient.cancelQueries({ queryKey: playlistQueryKey(token) });
			const previous = queryClient.getQueryData(playlistQueryKey(token));

			queryClient.setQueryData(playlistQueryKey(token), (current) =>
				current ? { ...current, playlist_media: media } : current
			);

			return { previous };
		},
		onError: (_error, _variables, context) => {
			if (context?.previous) {
				queryClient.setQueryData(playlistQueryKey(token), context.previous);
			}
		},
		onSuccess: (media) => {
			window.CinemataAnalytics?.track('playlist_reorder');
			queryClient.setQueryData(playlistQueryKey(token), (current) =>
				current ? { ...current, playlist_media: media } : current
			);
		},
		onSettled: () => {
			// The cover preview derives from the first item and the server-side
			// composite grid, so refetch after a reorder to pick both up.
			queryClient.invalidateQueries({ queryKey: playlistQueryKey(token) });
		},
	});
}

export function useMovePlaylistMediaMutation(token, config) {
	const reorderMutation = useReorderPlaylistMediaMutation(token, config);
	const { mutate } = reorderMutation;
	const move = useCallback(
		(media, fromIndex, toIndex) => {
			const nextMedia = moveItem(media, fromIndex, toIndex);
			if (nextMedia !== media) {
				mutate({ media: nextMedia, previousMedia: media });
			}
		},
		[mutate]
	);

	return { ...reorderMutation, move };
}

export function useRemovePlaylistMediaMutation(token, config) {
	const queryClient = useQueryClient();

	return useMutation({
		mutationFn: async ({ entry }) => {
			const response = await apiFetch(getPlaylistApiUrl(config, token), {
				method: 'PUT',
				body: {
					type: 'remove',
					...entryFields(entry),
				},
			});

			if (!response.ok) {
				throw new Error(`Failed to remove playlist media: ${response.status}`);
			}

			return entry;
		},
		onMutate: async ({ entry }) => {
			await queryClient.cancelQueries({ queryKey: playlistQueryKey(token) });
			const previous = queryClient.getQueryData(playlistQueryKey(token));

			queryClient.setQueryData(playlistQueryKey(token), (current) =>
				current
					? {
							...current,
							playlist_media: (current.playlist_media || []).filter(
								(item) => playlistEntryKey(item) !== playlistEntryKey(entry)
							),
						}
					: current
			);

			return { previous };
		},
		onError: (_error, _variables, context) => {
			if (context?.previous) {
				queryClient.setQueryData(playlistQueryKey(token), context.previous);
			}
		},
		onSuccess: (_result, { entry }) => {
			window.CinemataAnalytics?.track(
				'playlist_remove',
				{},
				entry.uid
					? {
							id: entry.uid,
							type: entry.media_type,
							context: 'playlist',
							revision: entry.analytics_revision,
							state: entry.state,
							title: entry.title,
						}
					: null
			);
		},
		onSettled: () => {
			queryClient.invalidateQueries({ queryKey: playlistQueryKey(token) });
		},
	});
}
