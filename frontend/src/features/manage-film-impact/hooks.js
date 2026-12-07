import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { deleteEntry, fetchEntries, fetchEntry, updateEntry } from './api';
import { filtersToApiParams } from './filters';

export const LIST_KEY = ['film-impact', 'list'];
const entryKey = (uid) => ['film-impact', 'entry', uid];

export function listKeyFor(filters) {
	return [...LIST_KEY, filtersToApiParams(filters).toString()];
}

export function useEntries(apiUrl, filters) {
	const queryKey = listKeyFor(filters);
	return useQuery({
		queryKey,
		queryFn: ({ signal }) => fetchEntries(apiUrl, queryKey[2], signal),
		placeholderData: keepPreviousData,
	});
}

/** One entry, for an old edit link to an entry that is not on the list's current page. */
export function useEntry(apiUrl, uid, { enabled }) {
	return useQuery({
		queryKey: entryKey(uid),
		queryFn: ({ signal }) => fetchEntry(apiUrl, uid, signal),
		enabled: Boolean(uid) && enabled,
	});
}

function moveCount(counts, from, to) {
	if (!counts || from === to) return counts;
	return { ...counts, [from]: Math.max(0, (counts[from] ?? 0) - 1), [to]: (counts[to] ?? 0) + 1 };
}

/**
 * Saves changes to one entry. The row is replaced in the list on screen and the
 * tab counts follow its status, but the list is not reloaded: an entry whose
 * status changed stays in view until the tab, filters or page change.
 */
export function useSaveEntry(apiUrl, listKey) {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: ({ entry, changes }) => updateEntry(apiUrl, entry.uid, changes),
		onSuccess: (saved, { entry }) => {
			queryClient.invalidateQueries({ queryKey: LIST_KEY, refetchType: 'none' });
			queryClient.setQueryData(entryKey(saved.uid), saved);
			queryClient.setQueryData(listKey, (data) =>
				data
					? {
							...data,
							results: data.results.map((row) => (row.uid === saved.uid ? saved : row)),
							counts: moveCount(data.counts, entry.status, saved.status),
						}
					: data
			);
		},
	});
}

/** Deletes one entry and drops it from the list on screen and from its tab counts. */
export function useDeleteEntry(apiUrl, listKey) {
	const queryClient = useQueryClient();
	return useMutation({
		mutationFn: (entry) => deleteEntry(apiUrl, entry.uid),
		onSuccess: (_result, entry) => {
			queryClient.invalidateQueries({ queryKey: LIST_KEY, refetchType: 'none' });
			queryClient.removeQueries({ queryKey: entryKey(entry.uid) });
			queryClient.setQueryData(listKey, (data) => {
				if (!data?.results.some((row) => row.uid === entry.uid)) return data;
				const counts = data.counts && {
					...data.counts,
					[entry.status]: Math.max(0, (data.counts[entry.status] ?? 0) - 1),
					all: Math.max(0, (data.counts.all ?? 0) - 1),
				};
				return {
					...data,
					count: Math.max(0, data.count - 1),
					results: data.results.filter((row) => row.uid !== entry.uid),
					counts,
				};
			});
		},
	});
}
